"""Immediate action feedback in the UI bridge preview mode."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication

from voxsolo.frontend.bridge import StudioBridge


class FrontendActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.directory = TemporaryDirectory(prefix="voxsolo-frontend-action-")
        self.addCleanup(self.directory.cleanup)
        self.bridge = StudioBridge(Path(self.directory.name), preview=True)
        self.addCleanup(self.bridge.deleteLater)

    def test_start_and_cancel_update_state_on_click(self):
        self.bridge.toggleSession()
        self.assertEqual(self.bridge.state, "preparing")
        self.assertEqual(self.bridge.busyOperation, "start")

        self.bridge.toggleSession()
        self.assertEqual(self.bridge.state, "cancelling")

    def test_stop_updates_state_on_click(self):
        self.bridge._state = "preparing"
        self.bridge._state = "running"
        self.bridge._busy_operation = "start"
        self.bridge.toggleSession()
        self.assertEqual(self.bridge.state, "stopping")

    def test_voice_selection_persists_and_is_used_on_start(self):
        root = Path(self.directory.name)
        bridge = StudioBridge(root)
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        catalog = {"voices": [{"id": "ssb0009", "name": "普通话女声 A"}, {"id": "ssb1711", "name": "普通话女声 B"}]}
        bridge._restore_voices(catalog)
        bridge.setVoice("missing")
        self.assertEqual(bridge.voiceId, "ssb0009")
        bridge.setVoice("ssb1711")
        self.assertEqual(bridge.voiceName, "普通话女声 B")
        bridge._persist()

        restarted = StudioBridge(root)
        self.addCleanup(restarted.deleteLater)
        restarted._restore_voices(catalog)
        self.assertEqual(restarted.voiceId, "ssb1711")
        bridge._command = Mock(return_value=True)
        bridge.toggleSession()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": None, "mode": "cable", "voice_id": "ssb1711",
        })
        bridge._state = "running"
        bridge.setVoice("ssb0009")
        self.assertEqual(bridge.voiceId, "ssb1711")

    def test_empty_voice_catalog_disables_live(self):
        self.bridge._restore_voices({"voices": []})
        self.assertEqual(self.bridge.voiceId, "")
        self.assertEqual(self.bridge.voices, [])
        self.assertFalse(self.bridge.canStart)

    def test_legacy_headphones_mode_migrates_to_monitoring_with_cable(self):
        settings = self.bridge._settings_store
        settings.write({"mode": "headphones", "monitor": False, "unrelated": "keep"})
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._restore_voices({"voices": self.bridge.voices})
        bridge._command = Mock(return_value=True)

        self.assertTrue(bridge.monitoring)
        bridge._persist()
        self.assertTrue(settings.read()["monitor"])
        self.assertNotIn("mode", settings.read())
        self.assertEqual(settings.read()["unrelated"], "keep")
        bridge.toggleSession()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": 3, "mode": "cable", "voice_id": "ssb0009",
        })

    def test_converted_output_status_follows_worker_and_stops_once(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._restore_voices({"voices": self.bridge.voices})
        bridge._command = Mock(return_value=True)

        bridge.useConverted()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": None, "mode": "cable", "voice_id": "ssb0009",
        })
        self.assertEqual(bridge.routePhase, "starting")
        bridge._on_message({"event": "status", "data": {"state": "running", "operation": "start"}})
        self.assertEqual(bridge.routePhase, "active")
        self.assertEqual(bridge.routeStatus, "变声输出中")
        bridge.toggleSession()
        bridge.stopOutput()
        bridge._command.assert_called_with("stop")
        self.assertEqual(bridge._command.call_count, 2)
        self.assertEqual(bridge.routeStatus, "正在停止输出")
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        self.assertEqual(bridge.routeStatus, "已停止输出")

    def test_virtual_microphone_test_and_install_do_not_open_real_mic(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._capabilities["live_conversion"] = True
        bridge._state = "idle"
        bridge._capabilities = {"virtual_microphone_setup": True}
        bridge._command = Mock(return_value=True)
        bridge.installVirtualMicrophone()
        bridge._command.assert_called_once_with("install_virtual_microphone")
        self.assertFalse(bridge.canConfigureVirtualMicrophone)
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        bridge._cable = 4
        bridge.testVirtualMicrophone()
        bridge._command.assert_called_with("test_virtual_microphone")
        bridge._on_message({"event": "virtual_microphone_test", "data": {"ok": True}})
        self.assertEqual(bridge.virtualMicrophoneResult, "测试通过，虚拟麦克风已收到测试音。")

    def test_imported_reference_can_be_file_only(self):
        bridge = self.bridge
        bridge.preview = False
        bridge._connected = True
        bridge._capabilities["voice_import"] = True
        bridge._command = Mock(return_value=True)
        reference = str(Path(self.directory.name) / "参考录音.wav")
        with patch("voxsolo.frontend.bridge.QFileDialog.getOpenFileName", return_value=(reference, "")):
            bridge.importVoice()
        bridge._command.assert_called_once_with("import_voice", {"path": reference})
        self.assertEqual(bridge.busyOperation, "import_voice")

        imported = {"id": "imported", "name": "自定义音色", "live": False, "file": True}
        bridge._on_message({"event": "voices_imported", "data": {
            "voices": [*bridge.voices, imported], "selected": "imported",
        }})
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        bridge.setVoice("imported")
        self.assertEqual(bridge.voiceId, "ssb0009")
        self.assertEqual(bridge.fileConversion["voiceId"], "imported")

    def test_file_only_worker_disables_live_controls(self):
        self.bridge._capabilities["live_conversion"] = False
        self.bridge._command = Mock(return_value=True)
        self.bridge.toggleSession()
        self.assertFalse(self.bridge.canStart)
        self.assertEqual(self.bridge.liveEngine, "")
        self.assertEqual(self.bridge.fileEngine, "Seed-VC v2")
        self.bridge._command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
