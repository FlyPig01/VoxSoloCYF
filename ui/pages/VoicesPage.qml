pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"
import "../theme" as T

Item {
    id: page
    objectName: "voicesPage"
    required property var vm
    readonly property bool canImport: vm.capabilities !== undefined && vm.capabilities.voice_import === true
    readonly property bool canManage: vm.capabilities !== undefined && vm.capabilities.voice_manage === true
    readonly property var importedVoices: (vm.voices || []).filter(function(voice) { return voice.imported === true; })
    readonly property var builtinVoices: (vm.voices || []).filter(function(voice) { return voice.imported !== true; })
    readonly property bool locked: vm.busyOperation === "start"

    function findVoice(voiceId) {
        var voices = vm.voices || [];
        for (var index = 0; index < voices.length; index++) {
            if (voices[index].id === voiceId)
                return voices[index];
        }
        return null;
    }

    function requestRename(voiceId) {
        var voice = page.findVoice(voiceId);
        if (!voice)
            return;
        renameDialog.voiceId = voiceId;
        voiceName.text = voice.name;
        renameDialog.open();
    }

    function requestDelete(voiceId) {
        var voice = page.findVoice(voiceId);
        if (!voice)
            return;
        deleteDialog.voiceId = voiceId;
        deleteDialog.voiceName = voice.name;
        deleteDialog.open();
    }

    Dialog {
        id: renameDialog
        objectName: "renameVoiceDialog"
        property string voiceId
        readonly property string trimmedName: voiceName.text.trim()
        // Qt strings use UTF-16. Count each surrogate pair as one character.
        readonly property int nameLength: trimmedName.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g, "x").length
        readonly property bool canSave: page.canManage && page.vm.canSelectVoice && nameLength > 0 && nameLength <= 96
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(420, page.width)
        modal: true
        closePolicy: Popup.CloseOnEscape
        title: qsTr("重命名参考音色")

        onOpened: {
            voiceName.forceActiveFocus();
            voiceName.selectAll();
        }
        onAccepted: page.vm.renameVoice(voiceId, trimmedName)

        contentItem: ColumnLayout {
            spacing: T.Theme.spaceTight
            TextField {
                id: voiceName
                objectName: "referenceVoiceName"
                Layout.fillWidth: true
                placeholderText: qsTr("音色名称")
                Accessible.name: qsTr("音色名称")
                selectByMouse: true
                color: T.Theme.text
                font.family: T.Theme.fontFamily
                font.pixelSize: T.Theme.fontBody
                onAccepted: {
                    if (renameDialog.canSave)
                        renameDialog.accept();
                }
                background: Rectangle {
                    radius: T.Theme.radiusSmall
                    color: T.Theme.surface
                    border.color: voiceName.activeFocus ? T.Theme.accent : T.Theme.strongBorder
                }
            }
            Label {
                Layout.fillWidth: true
                visible: renameDialog.nameLength > 96
                text: qsTr("名称最多 96 个字符。")
                color: T.Theme.danger
                wrapMode: Text.Wrap
            }
        }

        footer: DialogButtonBox {
            StudioButton {
                text: qsTr("取消")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
            StudioButton {
                objectName: "confirmRenameVoice"
                enabled: renameDialog.canSave
                text: qsTr("保存")
                tone: "primary"
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
        }
    }

    Dialog {
        id: deleteDialog
        objectName: "deleteVoiceDialog"
        property string voiceId
        property string voiceName
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(420, page.width)
        modal: true
        closePolicy: Popup.CloseOnEscape
        title: qsTr("删除参考音色")
        onOpened: cancelDelete.forceActiveFocus()
        onAccepted: page.vm.deleteVoice(voiceId)

        contentItem: Label {
            text: qsTr("从音色库删除“%1”？音色文件会从本机移除，你导入的原始文件不会被删除。").arg(deleteDialog.voiceName)
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: T.Theme.text
        }

        footer: DialogButtonBox {
            StudioButton {
                id: cancelDelete
                text: qsTr("取消")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
            StudioButton {
                objectName: "confirmDeleteVoice"
                enabled: page.canManage && page.vm.canSelectVoice
                text: qsTr("删除")
                tone: "danger"
                DialogButtonBox.buttonRole: DialogButtonBox.DestructiveRole
                onClicked: deleteDialog.accept()
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 22

        PageHeader {
            Layout.fillWidth: true
            title: qsTr("音色库")
            subtitle: qsTr("选择实时变声和音频变声使用的音色。")

            StudioButton {
                objectName: "importVoice"
                visible: page.canImport
                enabled: page.vm.canSelectVoice
                text: page.vm.busyOperation === "import_voice" ? qsTr("正在导入…") : qsTr("导入参考录音")
                iconName: "download"
                tone: "primary"
                onClicked: page.vm.importVoice()
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 7
            visible: page.locked

            Glyph {
                name: "info"
                stroke: T.Theme.secondary
                Layout.preferredWidth: 14
                Layout.preferredHeight: 14
            }

            Text {
                Layout.fillWidth: true
                text: qsTr("变声运行中，停止后可切换音色。")
                color: T.Theme.secondary
                font.family: T.Theme.fontFamily
                font.pixelSize: T.Theme.fontMeta
                wrapMode: Text.Wrap
            }
        }

        ScrollView {
            id: voiceScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

            ColumnLayout {
                width: voiceScroll.availableWidth
                spacing: 32

                VoiceSection {
                    Layout.fillWidth: true
                    visible: page.importedVoices.length > 0
                    title: qsTr("我的录音")
                    voices: page.importedVoices
                    selectedId: page.vm.voiceId
                    canUse: page.vm.canSelectVoice
                    canManage: page.canManage
                    onUseRequested: function(voiceId) { page.vm.setVoice(voiceId); }
                    onRenameRequested: function(voiceId) { page.requestRename(voiceId); }
                    onDeleteRequested: function(voiceId) { page.requestDelete(voiceId); }
                }

                VoiceSection {
                    Layout.fillWidth: true
                    visible: page.builtinVoices.length > 0
                    title: qsTr("内置音色")
                    voices: page.builtinVoices
                    selectedId: page.vm.voiceId
                    canUse: page.vm.canSelectVoice
                    canManage: page.canManage
                    onUseRequested: function(voiceId) { page.vm.setVoice(voiceId); }
                    onRenameRequested: function(voiceId) { page.requestRename(voiceId); }
                    onDeleteRequested: function(voiceId) { page.requestDelete(voiceId); }
                }

                Panel {
                    objectName: "voicesEmpty"
                    Layout.fillWidth: true
                    visible: (page.vm.voices || []).length === 0
                    implicitHeight: emptyColumn.implicitHeight + 64

                    ColumnLayout {
                        id: emptyColumn
                        anchors.centerIn: parent
                        width: Math.min(parent.width - 64, 440)
                        spacing: 12

                        Rectangle {
                            Layout.alignment: Qt.AlignHCenter
                            Layout.preferredWidth: 56
                            Layout.preferredHeight: 56
                            radius: T.Theme.radiusLarge
                            color: T.Theme.accentTint

                            Glyph {
                                anchors.centerIn: parent
                                name: "wave"
                                stroke: T.Theme.accent
                                width: 28
                                height: 28
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            text: qsTr("还没有可用的音色")
                            color: T.Theme.text
                            font.family: T.Theme.fontFamily
                            font.pixelSize: 16
                            font.weight: Font.DemiBold
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.Wrap
                        }

                        Text {
                            Layout.fillWidth: true
                            text: qsTr("导入 3–25 秒的清晰人声，就能在实时变声和音频变声中选用。")
                            color: T.Theme.secondary
                            font.family: T.Theme.fontFamily
                            font.pixelSize: T.Theme.fontBody
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.Wrap
                        }

                        StudioButton {
                            Layout.alignment: Qt.AlignHCenter
                            visible: page.canImport
                            enabled: page.vm.canSelectVoice
                            text: qsTr("导入参考录音")
                            iconName: "download"
                            tone: "primary"
                            onClicked: page.vm.importVoice()
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 7

                    Glyph {
                        name: "info"
                        stroke: T.Theme.muted
                        Layout.preferredWidth: 14
                        Layout.preferredHeight: 14
                        Layout.alignment: Qt.AlignTop
                    }

                    Text {
                        Layout.fillWidth: true
                        text: qsTr("参考录音需为 3–25 秒的清晰人声；音色只保存在本机，删除音色不会删除你的原始文件。")
                        color: T.Theme.secondary
                        font.family: T.Theme.fontFamily
                        font.pixelSize: T.Theme.fontMeta
                        wrapMode: Text.Wrap
                    }
                }

                Item { Layout.preferredHeight: 4 }
            }
        }
    }
}
