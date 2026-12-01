pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import "../theme" as T

Item {
    id: row
    required property var voice
    required property int index
    property bool selected: false
    property bool canUse: true
    property bool manageable: false
    signal useRequested()
    signal renameRequested()
    signal deleteRequested()

    readonly property var voiceData: voice || ({})
    readonly property bool selectable: voiceData.selectable === true
    readonly property bool interactive: canUse && selectable && !selected

    readonly property string sourceUrl: {
        var license = String(voiceData.license || "");
        var match = license.match(/https?:\/\/[^\s·]+/);
        return match ? match[0] : "";
    }

    readonly property string metaText: {
        var license = String(voiceData.license || "");
        if (sourceUrl.length > 0)
            license = license.replace(sourceUrl, "").replace(/^\s*·\s*|\s*·\s*$/g, "");
        return [String(voiceData.description || ""), String(voiceData.source || ""), license]
            .map(function(value) { return value.trim(); })
            .filter(function(value) { return value.length > 0; })
            .join(" · ");
    }

    implicitHeight: T.Theme.rowHeight
    height: T.Theme.rowHeight
    objectName: "voiceRow-" + (voiceData.id || index)
    activeFocusOnTab: interactive
    Accessible.role: Accessible.ListItem
    Accessible.name: String(voiceData.name || "")
        + (selectable ? "" : "，" + qsTr("不可用"))
        + (selected ? "，" + qsTr("当前音色") : "")
    Accessible.description: metaText
    Accessible.selected: selected

    Rectangle {
        id: highlight
        anchors.fill: parent
        anchors.leftMargin: 6
        anchors.rightMargin: 6
        anchors.topMargin: 5
        anchors.bottomMargin: 5
        radius: 10
        color: row.selected ? T.Theme.rowSelected
            : rowMouse.containsMouse && row.interactive ? T.Theme.rowHover : "transparent"
        Behavior on color { ColorAnimation { duration: 120 } }
    }

    Rectangle {
        visible: row.selected
        x: 10
        width: 3
        height: 24
        radius: 1.5
        anchors.verticalCenter: parent.verticalCenter
        color: T.Theme.accent
    }

    Rectangle {
        visible: row.index > 0
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.leftMargin: 80
        anchors.right: parent.right
        anchors.rightMargin: 20
        height: 1
        color: T.Theme.divider
    }

    MouseArea {
        id: rowMouse
        anchors.fill: parent
        enabled: row.interactive
        hoverEnabled: true
        cursorShape: row.interactive ? Qt.PointingHandCursor : Qt.ArrowCursor
        onClicked: {
            row.forceActiveFocus();
            row.useRequested();
        }
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 20
        anchors.rightMargin: 20
        spacing: 16

        MiniWave {
            Layout.preferredWidth: 44
            Layout.preferredHeight: 44
            Layout.alignment: Qt.AlignVCenter
            seed: String(row.voiceData.id || row.voiceData.name || "")
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: 2

            Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: String(row.voiceData.name || "")
                textFormat: Text.PlainText
                color: row.selectable ? T.Theme.text : T.Theme.secondary
                font.family: T.Theme.fontFamily
                font.pixelSize: T.Theme.fontSection
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                wrapMode: Text.NoWrap
            }

            Row {
                id: metaLine
                Layout.fillWidth: true
                Layout.preferredHeight: 20
                spacing: 6
                visible: row.metaText.length > 0 || row.sourceUrl.length > 0

                Text {
                    width: Math.max(0, Math.min(implicitWidth,
                        metaLine.width - (sourceLink.visible ? sourceLink.width + metaLine.spacing : 0)))
                    height: 18
                    y: 1
                    text: row.metaText
                    textFormat: Text.PlainText
                    color: T.Theme.secondary
                    font.family: T.Theme.fontFamily
                    font.pixelSize: T.Theme.fontMeta
                    elide: Text.ElideRight
                    wrapMode: Text.NoWrap
                    visible: text.length > 0
                }

                LinkLabel {
                    id: sourceLink
                    visible: row.sourceUrl.length > 0
                    url: row.sourceUrl
                    onActivated: {
                        if (row.sourceUrl.indexOf("https://") === 0 || row.sourceUrl.indexOf("http://") === 0)
                            Qt.openUrlExternally(row.sourceUrl);
                    }
                }
            }
        }

        RowLayout {
            Layout.alignment: Qt.AlignVCenter
            spacing: 6

            IconButton {
                objectName: "voiceRename-" + (row.voiceData.id || row.index)
                visible: row.manageable
                enabled: row.canUse
                glyph: "pencil"
                hint: qsTr("重命名")
                onClicked: row.renameRequested()
            }

            IconButton {
                objectName: "voiceDelete-" + (row.voiceData.id || row.index)
                visible: row.manageable
                enabled: row.canUse
                glyph: "trash"
                tone: "danger"
                hint: qsTr("删除")
                onClicked: row.deleteRequested()
            }

            QuietButton {
                objectName: "voiceSelect-" + (row.voiceData.id || row.index)
                visible: !row.selected && row.selectable
                enabled: row.canUse
                text: qsTr("使用")
                Accessible.name: qsTr("使用 %1").arg(String(row.voiceData.name || ""))
                onClicked: row.useRequested()
            }

            Rectangle {
                objectName: "voiceCurrent-" + (row.voiceData.id || row.index)
                visible: row.selected
                implicitWidth: currentRow.implicitWidth + 22
                implicitHeight: 30
                radius: 7
                color: T.Theme.accentTint

                Row {
                    id: currentRow
                    anchors.centerIn: parent
                    spacing: 5

                    Glyph {
                        name: "check"
                        stroke: T.Theme.accent
                        width: 13
                        height: 13
                        anchors.verticalCenter: parent.verticalCenter
                    }

                    Text {
                        text: qsTr("当前音色")
                        color: T.Theme.accent
                        font.family: T.Theme.fontFamily
                        font.pixelSize: T.Theme.fontMeta
                        font.weight: Font.DemiBold
                        anchors.verticalCenter: parent.verticalCenter
                    }
                }
            }
        }
    }

    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
            if (row.interactive)
                row.useRequested();
            event.accepted = true;
        }
    }
}
