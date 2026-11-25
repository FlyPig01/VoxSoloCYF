"""File routing exercises the full input, selected reference, and cancellation."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from voxsolo.backend.engines.meanvc2 import MeanVcPaths
from voxsolo.backend.main import Worker
from voxsolo.backend.reference_voices import Voice
from voxsolo.backend.session.file_conversion import ConvertedAudio
from voxsolo.shared.file_pitch import FilePitch


RATE = 48_000


class FileVoiceRouteTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        outbox = patch("voxsolo.backend.main.Outbox")
        outbox.start()
        self.addCleanup(outbox.stop)
        self.worker = Worker(self.root, Mock(), Mock())
        self.worker.gpu_reason = ""
        self.worker.file_device = "gpu"
        self.worker.file_event = Mock()
        self.voice = Voice("reference", "Test voice", "reference", "local", "source license",
                           self.root / "参考.wav", None)
        self.worker.voices = {self.voice.id: self.voice}
        samples = np.arange(RATE // 2, dtype=np.float32)
        self.audio = ConvertedAudio(self.root / "用户录音.wav",
                                    0.1 * np.sin(samples * (2 * np.pi * 163 / RATE)), RATE)
        self.args = {"path": str(self.audio.source), "voice_id": self.voice.id}

    def test_file_path_renders_full_input_with_selected_reference_and_does_not_open_devices(self):
        file_engine = Mock()
        output = self.audio.pcm * 20
        file_engine.convert.return_value = output
        self.worker.file_engine = file_engine
        with patch("voxsolo.backend.session.file_conversion.read_source_audio", return_value=self.audio):
            self.worker.convert_file(self.args)

        file_engine.warmup.assert_called_once_with(self.worker.cancelled)
        file_engine.convert.assert_called_once()
        pcm, rate, reference, cancel, progress = file_engine.convert.call_args.args
        self.assertIs(pcm, self.audio.pcm)
        self.assertEqual(rate, RATE)
        self.assertEqual(reference, self.voice.reference)
        self.assertIs(cancel, self.worker.cancelled)
        self.assertTrue(callable(progress))
        self.assertEqual(file_engine.convert.call_args.kwargs, {"pitch": FilePitch()})
        self.assertEqual(self.worker.file_event.call_args.args, ("convert_file", "ready"))
        self.assertEqual(self.worker.file_event.call_args.kwargs["pitch_mode"], "auto")
        self.assertEqual(self.worker.file_event.call_args.kwargs["pitch_tenths"], 0)
        self.assertNotIn("pitch_auto_tenths", self.worker.file_event.call_args.kwargs)
        self.assertEqual(self.worker.converted_audio.duration_seconds, self.audio.duration_seconds)
        self.assertLessEqual(float(np.max(np.abs(self.worker.converted_audio.pcm))), 0.990001)
        self.assertFalse(self.worker.converted_audio.pcm.flags.writeable)
        self.worker.audio.devices.assert_not_called()

    def test_cancelled_load_does_not_run_inference(self):
        file_engine = Mock()
        file_engine.warmup.return_value = False
        self.worker.file_engine = file_engine
        with patch("voxsolo.backend.session.file_conversion.read_source_audio", return_value=self.audio):
            self.worker.convert_file(self.args)
        file_engine.convert.assert_not_called()
        self.assertEqual(self.worker.file_event.call_args.args, ("convert_file", "cancelled"))
        self.assertIsNone(self.worker.converted_audio)

    def test_cancelled_retry_keeps_the_previous_result_for_the_same_voice(self):
        self.worker.converted_audio = self.audio
        self.worker.converted_voice_id = self.voice.id
        self.worker.file_engine = Mock()
        self.worker.file_engine.warmup.return_value = False
        with patch("voxsolo.backend.session.file_conversion.read_source_audio", return_value=self.audio):
            self.worker.convert_file({**self.args, "pitch_mode": "manual", "pitch_tenths": 34})
        self.assertIs(self.worker.converted_audio, self.audio)
        self.assertEqual(self.worker.file_event.call_args.args, ("convert_file", "cancelled"))

    def test_manual_file_pitch_reaches_gpu_and_is_reported_on_success(self):
        file_engine = Mock()
        file_engine.convert.return_value = self.audio.pcm.copy()
        self.worker.file_engine = file_engine
        args = {**self.args, "pitch_mode": "manual", "pitch_tenths": -47}
        with patch("voxsolo.backend.session.file_conversion.read_source_audio", return_value=self.audio):
            self.worker.convert_file(args)
        self.assertEqual(file_engine.convert.call_args.kwargs, {"pitch": FilePitch("manual", -47)})
        self.assertEqual(self.worker.file_event.call_args.kwargs["pitch_mode"], "manual")
        self.assertEqual(self.worker.file_event.call_args.kwargs["pitch_tenths"], -47)

    def test_auto_pitch_measurement_is_reported_on_success(self):
        file_engine = Mock()
        file_engine.last_pitch_tenths = 32
        file_engine.convert.return_value = self.audio.pcm.copy()
        self.worker.file_engine = file_engine
        with patch("voxsolo.backend.session.file_conversion.read_source_audio", return_value=self.audio):
            self.worker.convert_file(self.args)
        self.assertEqual(self.worker.file_event.call_args.kwargs["pitch_auto_tenths"], 32)

    def test_invalid_file_pitch_is_rejected_before_file_read(self):
        with patch("voxsolo.backend.session.file_conversion.read_source_audio") as read:
            args = {**self.args, "pitch_mode": "manual", "pitch_tenths": 241}
            with self.assertRaisesRegex(ValueError, "0.1 半音"):
                self.worker.convert_file(args)
        read.assert_not_called()

    def test_obsolete_raw_commands_cannot_open_the_microphone(self):
        with self.assertRaisesRegex(ValueError, "仅支持变声"):
            self.worker.dispatch("start", {"source": "raw"})
        with self.assertRaisesRegex(ValueError, "未知命令"):
            self.worker.dispatch("switch_source", {"source": "raw"})
        self.assertIsNone(self.worker.job)
        self.worker.audio.capture.assert_not_called()

    def test_unavailable_gpu_routes_file_to_cpu_and_reports_engine(self):
        self.worker.gpu_reason = "未检测到可用的 NVIDIA GPU 或驱动"
        self.worker.send = Mock()
        speaker = self.root / "speaker.npy"
        voice = Voice(self.voice.id, "Test voice", "reference", "local", "source license",
                      self.voice.reference, speaker)
        self.worker.voices[voice.id] = voice
        cpu_engine = Mock()
        cpu_engine.convert.return_value = self.audio.pcm.copy()
        with (
            patch("voxsolo.backend.session.file_conversion.read_source_audio", return_value=self.audio),
            patch("voxsolo.backend.engines.meanvc2_file.MeanVcFileEngine", return_value=cpu_engine) as engine_factory,
        ):
            self.worker.convert_file({**self.args, "pitch_mode": "manual", "pitch_tenths": 34})
        engine_factory.assert_called_once_with(
            MeanVcPaths.for_app(self.root, "120ms"), steps=4, fricative_repair=True,
        )
        self.assertEqual(cpu_engine.convert.call_args.args[2], speaker)
        self.assertEqual(cpu_engine.convert.call_args.kwargs, {})
        self.assertEqual(self.worker.file_event.call_args.kwargs["engine"], "CPU · MeanVC 2")
        self.assertNotIn("pitch_mode", self.worker.file_event.call_args.kwargs)
        events = [entry.args[0]["event"] for entry in self.worker.send.call_args_list]
        self.assertIn("compute_fallback", events)
