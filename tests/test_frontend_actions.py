"""Immediate action feedback in the UI bridge preview mode."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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

    def test_save_notification_exposes_recordings_folder_action(self):
        self.bridge._show_toast("原声和变声录音已保存。", action="openRecordings")
        self.assertEqual(self.bridge.toastAction, "openRecordings")

        self.bridge._clear_toast()
        self.assertEqual(self.bridge.toastAction, "")


if __name__ == "__main__":
    unittest.main()
