"""Worker startup cancellation, live voice selection, and command routing."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from voxsolo.backend.main import Worker, WorkerState
from voxsolo.backend.reference_voices import Voice


class WorkerResponsivenessTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="voxsolo-worker-actions-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.events = []
        outbox = mock.patch("voxsolo.backend.main.Outbox")
        outbox.start()
        self.addCleanup(outbox.stop)
        self.microphone = {"id": 1, "name": "Test microphone"}
        audio = SimpleNamespace(devices=lambda: {
            "inputs": [self.microphone], "outputs": [{"id": 2, "name": "CABLE Input", "virtual": True}], "cable": 2,
        })
        self.worker = Worker(self.root, audio, mock.Mock())
        self.worker.emit = lambda event, data: self.events.append((event, data))
        self.start_args = {"input": 1, "output": 2, "monitor": None, "mode": "cable"}

    def voice(self, voice_id, *, live=True):
        base = self.root / voice_id
        return Voice(voice_id, voice_id, "Voice profile", "local", "source license",
                     base / "reference.wav", base / "speaker.npy" if live else None)

    def test_same_live_voice_reuses_model_and_resets_the_stream(self):
        first_engine = mock.Mock()
        second_engine = mock.Mock()
        engine_factory = mock.Mock(side_effect=[first_engine, second_engine])
        first = self.voice("first")
        second = self.voice("second")
        self.worker.voices = {first.id: first, second.id: second}
        with mock.patch("voxsolo.backend.engines.meanvc2.MeanVcEngine", engine_factory):
            self.assertIs(self.worker.get_live_engine(first.id), first_engine)
            self.assertIs(self.worker.get_live_engine(first.id), first_engine)
            self.assertIs(self.worker.get_live_engine(second.id), second_engine)

        self.assertEqual(engine_factory.call_count, 2)
        self.assertEqual(engine_factory.call_args_list[0].args[1], first.speaker)
        self.assertEqual(engine_factory.call_args_list[1].args[1], second.speaker)
        for call in engine_factory.call_args_list:
            self.assertEqual(call.kwargs, {"device": "cpu", "output_prime_ms": 150, "steps": 3,
                                           "waveform_suppression": True})
        self.assertEqual(first_engine.warmup.call_count, 2)
        self.assertEqual(first_engine.reset.call_count, 2)
        second_engine.warmup.assert_called_once_with(self.worker.cancelled)
        second_engine.reset.assert_called_once_with()

    def test_cancel_during_engine_load_does_not_open_audio_devices(self):
        def load_engine(_voice_id):
            self.worker.cancelled.set()
            return mock.Mock()

        self.worker.get_live_engine = load_engine
        with mock.patch("voxsolo.backend.session.live.LiveSession") as live_session:
            self.worker.live(self.start_args)
        live_session.assert_not_called()
        self.assertIsNone(self.worker.session)

    def test_stop_acknowledges_once_and_distinguishes_pending_start(self):
        self.worker.job = SimpleNamespace(is_alive=lambda: True)
        self.worker.active_operation = "start"
        self.worker.current_state = WorkerState.PREPARING

        self.worker.dispatch("stop", {})
        self.assertTrue(self.worker.cancelled.is_set())
        self.assertEqual(self.events[-1][1]["state"], "cancelling")
        first_stop = self.worker.stop_requested_at

        self.worker.dispatch("stop", {})
        self.assertEqual(self.events[-1][1]["state"], "cancelling")
        self.assertEqual(self.worker.stop_requested_at, first_stop)

        self.worker.current_state = WorkerState.RUNNING
        self.worker.cancelled.clear()
        self.worker.dispatch("stop", {})
        self.assertEqual(self.events[-1][1]["state"], "stopping")

    def test_start_loads_selected_voice_after_preheating_another(self):
        first = self.voice("first")
        second = self.voice("second")
        self.worker.voices = {first.id: first, second.id: second}

        prepared, selected = mock.Mock(block_ms=40), mock.Mock(block_ms=40)
        factory = mock.Mock(side_effect=[prepared, selected])
        with (
            mock.patch("voxsolo.backend.engines.meanvc2.MeanVcEngine", factory),
            mock.patch("voxsolo.backend.session.live.LiveSession") as live_session,
        ):
            self.worker.warmup({"voice_id": first.id})
            self.worker.live({**self.start_args, "voice_id": second.id})

        self.assertIs(live_session.call_args.args[1], selected)
        self.assertEqual(self.worker.live_voice, second)
        self.assertEqual(factory.call_args.args[1], second.speaker)
        prepared.restore_threads.assert_called_once_with()
        selected.restore_threads.assert_called_once_with()
        for operation in ("warmup", "start"):
            with self.assertRaisesRegex(ValueError, "所选音色不可用"):
                self.worker.dispatch(operation, {**self.start_args, "voice_id": "../first"})

    def test_reference_with_no_speaker_feature_does_not_open_the_microphone(self):
        file_voice = self.voice("reference", live=False)
        self.worker.voices = {file_voice.id: file_voice}
        with (
            mock.patch("voxsolo.backend.engines.meanvc2.MeanVcEngine") as constructor,
            mock.patch("voxsolo.backend.session.live.LiveSession") as live_session,
            mock.patch("voxsolo.backend.engines.meanvc2.MeanVcPaths.can_prepare_speaker", return_value=False),
            self.assertRaisesRegex(ValueError, "缺少 CPU 音色提取组件"),
        ):
            self.worker.live({**self.start_args, "voice_id": file_voice.id})
        constructor.assert_not_called()
        live_session.assert_not_called()

    def test_existing_import_regenerates_invalid_feature_and_reuses_it(self):
        import numpy as np

        directory = self.root / "voice-imported"
        directory.mkdir()
        reference = directory / "reference.wav"
        reference.write_bytes(b"reference audio")
        speaker = directory / "speaker.npy"
        speaker.write_bytes(b"incomplete feature")
        voice = Voice("voice-imported", "Recorded voice", "Reference", "Local", "Local",
                      reference, speaker, imported=True)

        def prepare(_paths, staged_reference, output):
            self.assertEqual(staged_reference, reference)
            self.assertEqual(speaker.read_bytes(), b"incomplete feature")
            np.save(output, np.full((1, 256), 0.25, dtype=np.float32), allow_pickle=False)

        with (
            mock.patch("voxsolo.backend.engines.meanvc2.MeanVcPaths.can_prepare_speaker", return_value=True),
            mock.patch("voxsolo.backend.engines.meanvc2.prepare_speaker", side_effect=prepare) as extractor,
        ):
            self.assertEqual(self.worker.cpu_speaker(voice), speaker)
            self.assertEqual(self.worker.cpu_speaker(voice), speaker)
        extractor.assert_called_once()
        self.assertEqual(reference.read_bytes(), b"reference audio")
        self.assertEqual(set(directory.iterdir()), {reference, speaker})

    def test_state_rejects_skipping_preparation_and_keeps_wire_value_as_string(self):
        self.assertFalse(self.worker.status("running", "实时变声中"))
        self.assertIs(self.worker.current_state, WorkerState.IDLE)
        self.assertEqual(self.events, [])

        self.assertTrue(self.worker.status("preparing", "正在准备音色"))
        self.assertIs(self.worker.current_state, WorkerState.PREPARING)
        self.assertEqual(self.events[-1][1]["state"], "preparing")
        self.assertIsInstance(self.events[-1][1]["state"], str)

    def test_live_cuda_failure_releases_gpu_and_recovers_on_cpu(self):
        gpu = mock.Mock()
        cpu = mock.Mock()
        self.worker.gpu_reason = ""
        self.worker.get_live_engine = mock.Mock(side_effect=[gpu, cpu])
        self.worker.run_live = mock.Mock(side_effect=[RuntimeError("CUDA error: device lost"), None])
        self.worker.send = mock.Mock()
        self.worker.current_state = WorkerState.RUNNING
        self.worker.live({**self.start_args, "compute_device": "gpu"})
        self.assertEqual(self.worker.run_live.call_args.args[1], cpu)
        self.assertEqual(self.worker.get_live_engine.call_args_list, [
            mock.call("ssb0009", "gpu"), mock.call("ssb0009"),
        ])
        self.assertEqual(self.worker.send.call_args.args[0]["data"]["mode"], "live")
        self.assertTrue(self.worker.send.call_args.args[0]["data"]["retryable"])

    def test_live_gpu_backlog_releases_gpu_and_recovers_on_cpu(self):
        gpu = mock.Mock()
        cpu = mock.Mock()
        self.worker.gpu_reason = ""
        self.worker.get_live_engine = mock.Mock(side_effect=[gpu, cpu])
        self.worker.run_live = mock.Mock(side_effect=[
            RuntimeError("GPU 实时处理跟不上音频输入，已请求切换到 CPU。"), None,
        ])
        self.worker.send = mock.Mock()
        self.worker.current_state = WorkerState.RUNNING

        self.worker.live({**self.start_args, "compute_device": "gpu"})

        self.assertEqual(self.worker.run_live.call_args.args[1], cpu)
        self.assertEqual(self.worker.get_live_engine.call_args_list, [
            mock.call("ssb0009", "gpu"), mock.call("ssb0009"),
        ])
        self.assertEqual(self.worker.send.call_args.args[0]["data"]["mode"], "live")
        self.assertTrue(self.worker.send.call_args.args[0]["data"]["retryable"])

    def test_retired_commands_are_not_supported(self):
        for operation in ("record", "play", "save", "pitch", "calibrate", "calibration_retry",
                          "calibration_play", "calibration_confirm", "calibration_discard", "calibration_reset"):
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, "未知命令"):
                self.worker.dispatch(operation, {})

    def test_stop_without_active_job_leaves_the_worker_idle(self):
        self.worker.dispatch("stop", {})
        self.assertFalse(self.worker.cancelled.is_set())
        self.assertIs(self.worker.current_state, WorkerState.IDLE)


if __name__ == "__main__":
    unittest.main()
