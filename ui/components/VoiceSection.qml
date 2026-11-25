pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import "../theme" as T

ColumnLayout {
    id: section
    property string title: ""
    property var voices: []
    property string selectedId: ""
    property bool canUse: true
    property bool canManage: false
    signal useRequested(string id)
    signal renameRequested(string id)
    signal deleteRequested(string id)
    spacing: 10

    RowLayout {
        Layout.fillWidth: true
        spacing: 8

        Text {
            text: section.title
            color: T.Theme.sectionText
            font.family: T.Theme.fontFamily
            font.pixelSize: T.Theme.fontBody
            font.weight: Font.DemiBold
        }

        Badge {
            text: String(section.voices.length)
            tone: "neutral"
            dot: false
        }

        Item { Layout.fillWidth: true }
    }

    Panel {
        Layout.fillWidth: true
        radius: T.Theme.radiusLarge
        implicitHeight: rows.implicitHeight

        Column {
            id: rows
            width: parent.width

            Repeater {
                model: section.voices

                delegate: VoiceRow {
                    required property var modelData
                    width: rows.width
                    voice: modelData
                    selected: String(modelData.id) === section.selectedId
                    canUse: section.canUse
                    manageable: section.canManage && modelData.imported === true
                    onUseRequested: section.useRequested(String(modelData.id))
                    onRenameRequested: section.renameRequested(String(modelData.id))
                    onDeleteRequested: section.deleteRequested(String(modelData.id))
                }
            }
        }
    }
}
