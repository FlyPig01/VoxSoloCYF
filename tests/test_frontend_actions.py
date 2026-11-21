"""Immediate action feedback in the UI bridge preview mode."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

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
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        catalog = {"voices": [{"id": "p231", "name": "VCTK p231"}, {"id": "f1", "name": "大肥鱼"}]}
        bridge._restore_voices(catalog)
        bridge.setVoice("missing")
        self.assertEqual(bridge.voiceId, "p231")
        bridge.setVoice("f1")
        self.assertEqual(bridge.voiceName, "大肥鱼")
        bridge._persist()

        restarted = StudioBridge(root)
        self.addCleanup(restarted.deleteLater)
        restarted._restore_voices(catalog)
        self.assertEqual(restarted.voiceId, "f1")
        bridge._command = Mock(return_value=True)
        bridge.toggleSession()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": None, "mode": "cable", "pitch": 0,
            "block_ms": 250, "voice_id": "f1",
        })
        bridge._state = "running"
        bridge.setVoice("p231")
        self.assertEqual(bridge.voiceId, "f1")

    def test_voice_catalog_falls_back_only_for_older_worker(self):
        self.bridge._restore_voices({})
        self.assertEqual(self.bridge.voiceId, "p231")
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
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._command = Mock(return_value=True)

        self.assertTrue(bridge.monitoring)
        bridge._persist()
        self.assertTrue(settings.read()["monitor"])
        self.assertNotIn("mode", settings.read())
        self.assertEqual(settings.read()["unrelated"], "keep")
        bridge.toggleSession()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": 3, "mode": "cable", "pitch": 0, "block_ms": 250,
        })

    def test_raw_and_converted_switch_on_a_single_live_session(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._capabilities = {"live_sources": True}
        bridge._command = Mock(return_value=True)

        bridge.useRaw()
        bridge._command.assert_called_once_with("start", {
            "input": 2, "output": 4, "monitor": None, "mode": "cable", "pitch": 0, "block_ms": 250,
            "source": "raw",
        })
        self.assertEqual(bridge.routePhase, "starting")
        bridge._on_message({"event": "status", "data": {"state": "running", "operation": "start"}})
        bridge._on_message({"event": "route", "data": {"source": "raw", "phase": "active"}})
        self.assertEqual(bridge.routeStatus, "原声输出中")
        bridge.toggleSession()
        bridge._command.assert_called_with("switch_source", {"source": "converted"})
        self.assertEqual(bridge.routePhase, "starting")
        bridge._on_message({"event": "route", "data": {"source": "converted", "phase": "active"}})
        bridge.useRaw()
        bridge._command.assert_called_with("switch_source", {"source": "raw"})
        bridge.stopOutput()
        bridge._command.assert_called_with("stop")
        bridge._on_message({"event": "route", "data": {"source": "raw", "phase": "active"}})
        self.assertEqual(bridge.routeStatus, "正在停止输出")
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        self.assertEqual(bridge.routeStatus, "已停止输出")

    def test_virtual_microphone_test_and_install_do_not_open_real_mic(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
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

    def test_calibration_waits_for_audio_release_and_requires_explicit_choice(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = bridge._devices_ready = True
        bridge._input, bridge._output, bridge._cable = 2, 3, 4
        bridge._state = "idle"
        bridge._capabilities = {"calibration": True}
        bridge._calibration_prompts = ["先读这句话。", "再读下面一句。"]
        bridge._command = Mock(return_value=True)

        self.assertTrue(bridge.openCalibration())
        self.assertFalse(bridge.canStart)
        bridge.recordCalibration()
        bridge._command.assert_called_once_with("calibrate", {
            "input": 2, "voice_id": "p231", "block_ms": 250, "pitch": 0,
        })
        bridge._on_message({"event": "status", "data": {"state": "preparing", "operation": "calibrate"}})
        bridge._on_message({"event": "calibration_prompt", "data": {"text": "先读这句话。", "seconds": 13}})
        self.assertEqual(bridge.calibrationScript, "先读这句话。")
        self.assertEqual(bridge.calibrationPromptSeconds, 13)
        bridge._on_message({"event": "calibration_progress", "data": {"done": 1, "total": 4}})
        self.assertEqual(bridge.calibrationStage, "processing")
        self.assertEqual(bridge.calibrationProgress, 0.25)
        bridge._on_message({"event": "calibration_result", "data": {
            "status": "needs_listening", "candidates": [{"id": "a"}, {"id": "b"}, {"id": "c"}],
        }})
        self.assertEqual(bridge.calibrationChoices, ["a", "b"])
        bridge.applyCalibration("a")
        self.assertEqual(bridge._command.call_count, 1)

        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        bridge.playCalibration("b")
        bridge._command.assert_called_with("calibration_play", {"id": "b", "output": 3})
        bridge._on_message({"event": "status", "data": {"state": "preparing", "operation": "calibration_play"}})
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        self.assertEqual(bridge.calibrationPlaying, "")
        bridge.applyCalibration("b")
        bridge._command.assert_called_with("calibration_confirm", {"id": "b"})
        bridge._pending[101] = ("calibration_confirm", 0)
        bridge._on_message({"id": 101, "ok": True, "result": {}})
        self.assertEqual(bridge.calibrationStage, "closed")
        self.assertTrue(bridge.canStart)

    def test_cancelled_calibration_ignores_in_flight_results(self):
        bridge = StudioBridge(Path(self.directory.name))
        self.addCleanup(bridge.deleteLater)
        bridge._connected = True
        bridge._calibration_stage = "processing"
        bridge._command = Mock(return_value=True)
        bridge._on_message({"event": "status", "data": {"state": "preparing", "operation": "calibrate"}})
        bridge.cancelCalibration(False)
        bridge._command.assert_called_once_with("stop")
        bridge._on_message({"event": "calibration_result", "data": {
            "status": "needs_listening", "candidates": [{"id": "a"}],
        }})
        self.assertEqual(bridge.calibrationStage, "cancelling")
        self.assertEqual(bridge.calibrationChoices, [])
        bridge._on_message({"event": "status", "data": {"state": "idle", "operation": ""}})
        self.assertEqual(bridge.calibrationStage, "closed")


if __name__ == "__main__":
    unittest.main()
