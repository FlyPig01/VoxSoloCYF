"""Worker startup cancellation and persistent-engine regression checks."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from voxsolo.backend.main import Worker, WorkerState


class WorkerResponsivenessTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(prefix="voxsolo-worker-actions-")
        self.addCleanup(self.directory.cleanup)
        self.events = []
        self.outbox_patch = mock.patch("voxsolo.backend.main.Outbox")
        outbox_class = self.outbox_patch.start()
        self.addCleanup(self.outbox_patch.stop)
        audio = SimpleNamespace(devices=lambda: {"inputs": [], "outputs": []})
        self.worker = Worker(Path(self.directory.name), audio, mock.Mock())
        self.worker.emit = lambda event, data: self.events.append((event, data))

    def test_same_engine_is_warmed_once_and_new_block_is_warmed_once(self):
        first_engine = mock.Mock()
        second_engine = mock.Mock()
        engine_factory = mock.Mock(side_effect=[first_engine, second_engine])
        files = SimpleNamespace(base=Path("base"), voice=Path("voice.pth"), index=Path("voice.index"))
        with mock.patch("voxsolo.backend.main.model_files", return_value=files), \
                mock.patch("voxsolo.backend.engines.rvc.RvcEngine", engine_factory):
            self.assertIs(self.worker.get_engine(160, 0), first_engine)
            self.assertIs(self.worker.get_engine(160, 3), first_engine)
            self.assertIs(self.worker.get_engine(200, 3), second_engine)

        self.assertEqual(engine_factory.call_count, 2)
        first_engine.warmup.assert_called_once_with()
        second_engine.warmup.assert_called_once_with()
        first_engine.reset.assert_called_once_with()
        second_engine.reset.assert_not_called()
        self.assertEqual(first_engine.set_pitch.call_args_list, [mock.call(0), mock.call(3)])

    def test_cancel_during_engine_load_does_not_open_audio_devices(self):
        self.worker.validate_start = lambda _args: None

        def load_engine(_block, _pitch):
            self.worker.cancelled.set()
            return mock.Mock()

        self.worker.get_engine = load_engine
        arguments = {"input": 1, "output": 2, "monitor": None, "mode": "headphones",
                     "pitch": 0, "block_ms": 160}
        with mock.patch("voxsolo.backend.session.live.LiveSession") as live_session:
            self.worker.live(arguments)
        live_session.assert_not_called()
        self.assertIsNone(self.worker.session)

    def test_stop_acknowledges_once_and_distinguishes_pending_start(self):
        self.worker.job = SimpleNamespace(is_alive=lambda: True)
        self.worker.active_operation = "start"
        self.worker.current_state = "preparing"

        self.worker.dispatch("stop", {})
        self.assertTrue(self.worker.cancelled.is_set())
        self.assertEqual(self.events[-1][1]["state"], "cancelling")
        first_stop = self.worker.stop_requested_at

        self.worker.dispatch("stop", {})
        self.assertEqual(self.events[-1][1]["state"], "cancelling")
        self.assertEqual(self.worker.stop_requested_at, first_stop)

        self.worker.current_state = "running"
        self.worker.cancelled.clear()
        self.worker.dispatch("stop", {})
        self.assertEqual(self.events[-1][1]["state"], "stopping")

    def test_state_rejects_skipping_preparation_and_keeps_wire_value_as_string(self):
        self.assertFalse(self.worker.status("running", "实时转换中"))
        self.assertIs(self.worker.current_state, WorkerState.IDLE)
        self.assertEqual(self.events, [])

        self.assertTrue(self.worker.status("preparing", "正在准备音色"))
        self.assertIs(self.worker.current_state, WorkerState.PREPARING)
        self.assertEqual(self.events[-1][1]["state"], "preparing")
        self.assertIsInstance(self.events[-1][1]["state"], str)

    def test_removed_audition_commands_are_not_supported(self):
        for operation in ("record", "play", "save"):
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, "未知命令"):
                self.worker.dispatch(operation, {})


if __name__ == "__main__":
    unittest.main()
