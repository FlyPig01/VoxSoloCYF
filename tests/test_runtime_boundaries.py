"""Stable process, state, and user-message boundaries."""

import unittest

from voxsolo.frontend.bridge import UiState, UiStateMachine
from voxsolo.shared.errors import user_error_message
from voxsolo.shared.runtime_env import PYTHON_UTF8_ENV


class RuntimeBoundaryTests(unittest.TestCase):
    def test_worker_python_processes_use_utf8_for_stdio(self):
        self.assertEqual(PYTHON_UTF8_ENV, {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        })

    def test_authored_chinese_errors_are_preserved(self):
        self.assertEqual(user_error_message("请先选择有效的音频设备"), "请先选择有效的音频设备")

    def test_diagnostic_details_are_replaced_with_actionable_message(self):
        details = (
            "FileNotFoundError: C:\\Users\\user\\VoxSoloCYF\\worker\\VoxSoloWorker.exe",
            "Traceback (most recent call last):\n  File \"C:\\work\\main.py\"",
            "ImportError: No module named torch",
        )
        for detail in details:
            with self.subTest(detail=detail):
                message = user_error_message(detail)
                self.assertNotIn("C:\\", message)
                self.assertNotIn("Traceback", message)
                self.assertNotIn("ImportError", message)
                self.assertIn("导出诊断报告", message)

    def test_state_machine_rejects_skipping_startup(self):
        machine = UiStateMachine(UiState.IDLE)
        with self.assertRaises(ValueError):
            machine.transition(UiState.RUNNING)
        self.assertIs(machine.state, UiState.IDLE)

    def test_state_machine_accepts_start_and_cancel(self):
        machine = UiStateMachine(UiState.IDLE)
        machine.transition("preparing")
        machine.transition(UiState.CANCELLING)
        self.assertIs(machine.state, UiState.CANCELLING)


if __name__ == "__main__":
    unittest.main()
