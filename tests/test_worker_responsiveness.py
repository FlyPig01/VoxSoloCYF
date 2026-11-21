"""Worker startup cancellation and persistent-engine regression checks."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from voxsolo.backend.calibration_session import profile_key
from voxsolo.backend.main import Worker, WorkerState
from voxsolo.shared.paths import ModelFiles
from voxsolo.shared.voices import Voice


class WorkerResponsivenessTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(prefix="voxsolo-worker-actions-")
        self.addCleanup(self.directory.cleanup)
        self.events = []
        self.outbox_patch = mock.patch("voxsolo.backend.main.Outbox")
        self.outbox_patch.start()
        self.addCleanup(self.outbox_patch.stop)
        self.microphone = {"id": 1, "name": "Test microphone"}
        audio = SimpleNamespace(devices=lambda: {"inputs": [self.microphone], "outputs": []})
        self.worker = Worker(Path(self.directory.name), audio, mock.Mock())
        self.worker.emit = lambda event, data: self.events.append((event, data))

    def test_same_engine_is_warmed_once_and_new_block_is_warmed_once(self):
        first_engine = mock.Mock()
        second_engine = mock.Mock()
        engine_factory = mock.Mock(side_effect=[first_engine, second_engine])
        files = ModelFiles(Path("base"), Path("voice.pth"), Path("voice.index"))
        self.worker.voices = {"p231": Voice("p231", "p231", "baseline", "VCTK", "Apache-2.0",
                                            files, "a" * 64, "b" * 64, 0.3)}
        with mock.patch("voxsolo.backend.engines.rvc.RvcEngine", engine_factory):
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
        self.worker.validate_start = lambda _args: self.microphone
        self.worker.get_voice = mock.Mock(return_value=SimpleNamespace(
            id="p231", model_sha256="a" * 64, index_sha256="b" * 64))

        def load_engine(_block, _pitch, _voice, *, profile):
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

    def test_start_does_not_reuse_a_different_preheated_voice(self):
        for voice_id in ("dafeiyu", "maobailing"):
            directory = Path(voice_id)
            files = ModelFiles(Path("base"), directory / "voice.pth", directory / "voice.index")
            voice = Voice(voice_id, voice_id, "女声", "local", "source license", files, "a" * 64, "b" * 64, 0)
            if self.worker.voices is None:
                self.worker.voices = {}
            self.worker.voices[voice_id] = voice

        self.worker.validate_start = lambda _args: self.microphone
        prepared, selected = mock.Mock(), mock.Mock()
        args = {"input": 1, "output": 2, "mode": "headphones", "block_ms": 160, "pitch": 0}
        factory = mock.Mock(side_effect=[prepared, selected])
        with mock.patch("voxsolo.backend.engines.rvc.RvcEngine", factory), \
                mock.patch("voxsolo.backend.session.live.LiveSession") as live_session:
            self.worker.warmup({**args, "voice_id": "dafeiyu"})
            self.worker.live({**args, "voice_id": "maobailing"})

        self.assertIs(live_session.call_args.args[1], selected)
        self.assertEqual(self.worker.engine_voice.id, "maobailing")
        self.assertEqual(factory.call_args.args, (Path("base"), Path("maobailing/voice.pth"), None))
        self.assertEqual(factory.call_args.kwargs["index_rate"], 0)
        self.assertEqual(factory.call_args.kwargs["expected_model_sha256"], "a" * 64)
        for operation in ("warmup", "start"):
            with self.assertRaisesRegex(ValueError, "所选音色不可用"):
                self.worker.dispatch(operation, {**args, "voice_id": "../p231"})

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

    def test_confirmed_calibration_reuses_voice_device_and_block_profile(self):
        from voxsolo.backend.calibration import CalibrationCandidate, CalibrationConfig

        files = ModelFiles(Path("base"), Path("voice.pth"), Path("voice.index"))
        voice = Voice("p231", "p231", "baseline", "VCTK", "Apache-2.0", files, "a" * 64, "b" * 64, 0.3)
        self.worker.voices = {"p231": voice}
        self.worker.validate_start = lambda _args: self.microphone
        key = profile_key(voice, self.microphone, 160)
        chosen = CalibrationConfig(pitch=5, index_rate=0, formant=0.5, context_ms=2500)
        self.worker.calibration_key = key
        self.worker.calibration_candidates = {"1": CalibrationCandidate("1", chosen, object())}

        self.assertFalse(self.worker.calibration_store.path.exists())
        self.assertEqual(self.worker.dispatch("calibration_confirm", {"id": "1"})["config"]["pitch"], 5)
        self.assertEqual(self.worker.calibration_store.confirmed(key), chosen)
        self.assertEqual(self.worker.calibration_candidates, {})
        self.assertNotIn("preview", self.worker.calibration_store.path.read_text(encoding="utf-8"))
        self.assertIsNone(self.worker.calibration_store.confirmed(profile_key(voice, self.microphone, 200)))
        self.assertIsNone(self.worker.calibration_store.confirmed(profile_key(voice, {"name": "Other"}, 160)))

        args = {"input": 1, "output": 2, "mode": "headphones", "block_ms": 160, "pitch": 0}
        with mock.patch("voxsolo.backend.engines.rvc.RvcEngine") as constructor, \
                mock.patch("voxsolo.backend.session.live.LiveSession"):
            self.worker.live(args)
            self.assertEqual(constructor.call_args.kwargs["pitch"], 5)
            self.assertEqual(constructor.call_args.kwargs["formant"], 0.5)
            self.assertEqual(constructor.call_args.kwargs["index_rate"], 0)
            self.assertEqual(constructor.call_args.kwargs["context_ms"], 2500)

    def test_explicit_rejection_excludes_candidates_without_confirming_them(self):
        from voxsolo.backend.calibration import CalibrationCandidate, CalibrationConfig

        voice = SimpleNamespace(id="p231", model_sha256="a" * 64, index_sha256="b" * 64)
        key = profile_key(voice, self.microphone, 160)
        setting = CalibrationConfig(pitch=4, index_rate=0.3)
        self.worker.calibration_key = key
        self.worker.calibration_candidates = {"1": CalibrationCandidate("1", setting, object())}

        self.worker.dispatch("calibration_discard", {"reject": True})
        self.assertEqual(self.worker.calibration_store.excluded(key), (setting,))
        self.assertIsNone(self.worker.calibration_store.confirmed(key))
        self.assertEqual(self.worker.calibration_candidates, {})


if __name__ == "__main__":
    unittest.main()
