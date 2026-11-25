import QtQuick

Canvas {
    id: glyph
    property string name: "wave"
    property color stroke: "#73817E"
    property real lineWidth: 1.8
    implicitWidth: 22
    implicitHeight: 22
    onNameChanged: requestPaint()
    onStrokeChanged: requestPaint()
    onLineWidthChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()

    onPaint: {
        var context = getContext("2d");
        context.clearRect(0, 0, width, height);
        var size = Math.min(width, height);
        var viewport = name === "play" || name === "stop" || name === "cancel" ? 22 : 20;
        context.save();
        context.translate((width - size) / 2, (height - size) / 2);
        context.scale(size / viewport, size / viewport);
        context.strokeStyle = stroke;
        context.lineWidth = lineWidth;
        context.lineCap = "round";
        context.lineJoin = "round";
        context.beginPath();
        if (name === "play") {
            context.moveTo(6.5, 4); context.lineTo(20, 11); context.lineTo(6.5, 18); context.closePath();
            context.fillStyle = stroke; context.fill();
        } else if (name === "stop") {
            context.rect(5.5, 5.5, 11, 11); context.fillStyle = stroke; context.fill();
        } else if (name === "cancel") {
            context.moveTo(6, 6); context.lineTo(16, 16); context.moveTo(16, 6); context.lineTo(6, 16);
        } else if (name === "microphone") {
            context.moveTo(7, 5);
            context.arc(10, 5, 3, Math.PI, 2 * Math.PI);
            context.lineTo(13, 10);
            context.arc(10, 10, 3, 0, Math.PI);
            context.closePath();
            context.moveTo(4, 10); context.arc(10, 10, 6, Math.PI, 0, true);
            context.moveTo(10, 16); context.lineTo(10, 19); context.moveTo(7, 19); context.lineTo(13, 19);
        } else if (name === "headphones") {
            context.arc(10, 10, 7, Math.PI, 0);
            context.moveTo(3, 10); context.lineTo(3, 15); context.lineTo(6, 15); context.lineTo(6, 10);
            context.moveTo(14, 10); context.lineTo(14, 15); context.lineTo(17, 15); context.lineTo(17, 10);
        } else if (name === "volumeOff") {
            context.moveTo(3, 8); context.lineTo(6, 8); context.lineTo(10, 5); context.lineTo(10, 15);
            context.lineTo(6, 12); context.lineTo(3, 12); context.closePath();
            context.moveTo(13, 8); context.lineTo(17, 12); context.moveTo(17, 8); context.lineTo(13, 12);
        } else if (name === "fileAudio") {
            context.moveTo(5, 2.5); context.lineTo(12, 2.5); context.lineTo(16, 6.5); context.lineTo(16, 18);
            context.lineTo(5, 18); context.closePath(); context.moveTo(12, 3); context.lineTo(12, 7); context.lineTo(16, 7);
            context.moveTo(7.5, 12); context.lineTo(7.5, 15); context.moveTo(10.5, 10); context.lineTo(10.5, 16);
            context.moveTo(13.5, 12); context.lineTo(13.5, 15);
        } else if (name === "folder") {
            context.moveTo(2.5, 6); context.lineTo(8, 6); context.lineTo(10, 8); context.lineTo(17.5, 8);
            context.lineTo(16, 17); context.lineTo(3.5, 17); context.closePath();
            context.moveTo(3, 6); context.lineTo(4, 3.5); context.lineTo(9, 3.5); context.lineTo(11, 6);
        } else if (name === "download") {
            context.moveTo(10, 3); context.lineTo(10, 13); context.moveTo(6, 9); context.lineTo(10, 13); context.lineTo(14, 9);
            context.moveTo(4, 15); context.lineTo(4, 18); context.lineTo(16, 18); context.lineTo(16, 15);
        } else if (name === "check") {
            context.moveTo(4, 10.5); context.lineTo(8, 14.5); context.lineTo(16, 5.5);
        } else if (name === "settings") {
            var radii = [6.5, 8.5, 8.5, 6.5];
            var offsets = [-0.22, -0.18, 0.18, 0.22];
            for (var tooth = 0; tooth < 8; tooth++) {
                for (var corner = 0; corner < radii.length; corner++) {
                    var angle = tooth * Math.PI / 4 + offsets[corner];
                    var x = 10 + radii[corner] * Math.cos(angle);
                    var y = 10 + radii[corner] * Math.sin(angle);
                    if (tooth === 0 && corner === 0)
                        context.moveTo(x, y);
                    else
                        context.lineTo(x, y);
                }
            }
            context.closePath();
            context.moveTo(12.7, 10);
            context.arc(10, 10, 2.7, 0, Math.PI * 2);
        } else if (name === "tune") {
            context.moveTo(3, 5); context.lineTo(7, 5);
            context.moveTo(10, 5); context.lineTo(17, 5);
            context.moveTo(7, 3); context.lineTo(7, 7);
            context.moveTo(3, 10); context.lineTo(12, 10);
            context.moveTo(15, 10); context.lineTo(17, 10);
            context.moveTo(12, 8); context.lineTo(12, 12);
            context.moveTo(3, 15); context.lineTo(7, 15);
            context.moveTo(10, 15); context.lineTo(17, 15);
            context.moveTo(7, 13); context.lineTo(7, 17);
        } else if (name === "retry") {
            context.arc(10, 10, 6, Math.PI * 0.15, Math.PI * 1.8);
            context.moveTo(13.5, 3.5); context.lineTo(17, 4); context.lineTo(16.5, 7.5);
        } else if (name === "arrowRight") {
            context.moveTo(3, 10); context.lineTo(16, 10); context.moveTo(11, 5); context.lineTo(16, 10); context.lineTo(11, 15);
        } else if (name === "chevronDown") {
            context.moveTo(5, 8); context.lineTo(10, 13); context.lineTo(15, 8);
        } else if (name === "chevronUp") {
            context.moveTo(5, 12); context.lineTo(10, 7); context.lineTo(15, 12);
        } else if (name === "info") {
            context.arc(10, 10, 7, 0, Math.PI * 2);
            context.moveTo(10, 9); context.lineTo(10, 15); context.moveTo(10, 6); context.lineTo(10, 6.2);
        } else if (name === "pencil") {
            context.moveTo(4.5, 15.5); context.lineTo(5.5, 11.5);
            context.lineTo(13.5, 3.5); context.lineTo(16.5, 6.5);
            context.lineTo(8.5, 14.5); context.closePath();
            context.moveTo(12.5, 4.5); context.lineTo(15.5, 7.5);
        } else if (name === "trash") {
            context.moveTo(3.5, 5.5); context.lineTo(16.5, 5.5);
            context.moveTo(8, 3.5); context.lineTo(12, 3.5);
            context.moveTo(5.5, 5.5); context.lineTo(6.3, 17);
            context.lineTo(13.7, 17); context.lineTo(14.5, 5.5);
            context.moveTo(8.5, 9); context.lineTo(8.5, 13.5);
            context.moveTo(11.5, 9); context.lineTo(11.5, 13.5);
        } else if (name === "external") {
            context.moveTo(11, 4); context.lineTo(16, 4); context.lineTo(16, 9);
            context.moveTo(16, 4); context.lineTo(9.5, 10.5);
            context.moveTo(14.5, 12); context.lineTo(14.5, 16);
            context.lineTo(4, 16); context.lineTo(4, 5.5); context.lineTo(8, 5.5);
        } else {
            context.moveTo(4, 12); context.lineTo(4, 8); context.moveTo(8, 16); context.lineTo(8, 4);
            context.moveTo(12, 13); context.lineTo(12, 7); context.moveTo(16, 11); context.lineTo(16, 9);
        }
        context.stroke();
        context.restore();
    }
}
