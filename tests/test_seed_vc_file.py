from contextlib import nullcontext
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from importlib.util import find_spec
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from voxsolo.backend.engines.seed_vc import (
    SeedVcEngine, SeedVcPaths, _Cancelled, _MEL_HOP, _align_pitch, _auto_pitch_tenths, _infer_f0,
)
from voxsolo.backend.main import Worker
from voxsolo.shared.file_pitch import FilePitch


class SeedVcFileTests(unittest.TestCase):
    def test_worker_file_and_sentence_routes_use_their_own_synthesis_steps(self):
        with (
            TemporaryDirectory() as directory,
            patch("voxsolo.backend.main.Outbox"),
            patch.object(SeedVcEngine, "warmup", return_value=True),
        ):
            worker = Worker(Path(directory), Mock(), Mock())
            worker.get_voice = Mock(return_value=Mock())
            self.assertTrue(worker.prepare_file_engine("gpu"))
            file_engine = worker.file_engine
            sentence_engine = worker.get_live_engine("voice-id", "gpu")

        torch = Mock()
        torch.cat.return_value = Mock(shape=(1, 2, 1))
        torch.autocast.return_value = nullcontext()
        condition = np.zeros((1, 1, 1), dtype=np.float32)
        prompt_mel = np.zeros((1, 128, 1), dtype=np.float32)
        wave = np.zeros(_MEL_HOP, dtype=np.float32)
        for engine, steps in ((file_engine, 50), (sentence_engine, 30)):
            with self.subTest(steps=steps):
                engine._models = Mock()
                vocoder_result = engine._models.vocoder.return_value
                vocoder_result.reshape.return_value.float.return_value.cpu.return_value.numpy.return_value = wave
                engine._models.cfm.inference.return_value = MagicMock()
                actual = engine._synthesize(torch, condition, condition, prompt_mel, Mock(), Event(), Mock())
                np.testing.assert_array_equal(actual, wave)
                self.assertEqual(engine._models.cfm.inference.call_args.kwargs["n_timesteps"], steps)

    @unittest.skipUnless(find_spec("torch"), "requires the model runtime")
    def test_manual_pitch_multiplies_only_voiced_source_frames(self):
        import torch

        source = torch.tensor([[0.0, 0.5, 100.0, 220.0, 0.0]])
        target = torch.tensor([[0.0, 320.0, 275.0]])
        for shift, ratio in ((-240, 0.25), (-120, 0.5), (0, 1.0), (1, 2 ** (1 / 120)), (240, 4.0)):
            with self.subTest(shift=shift):
                result = _align_pitch(source, target, FilePitch("manual", shift))
                expected = torch.tensor([[0.0, 0.5, 100.0 * ratio, 220.0 * ratio, 0.0]])
                torch.testing.assert_close(result, expected)
        torch.testing.assert_close(source, torch.tensor([[0.0, 0.5, 100.0, 220.0, 0.0]]))
        torch.testing.assert_close(target, torch.tensor([[0.0, 320.0, 275.0]]))

    @unittest.skipUnless(find_spec("torch"), "requires the model runtime")
    def test_auto_pitch_keeps_median_alignment(self):
        import torch

        source = torch.tensor([[0.0, 100.0, 200.0, 400.0]])
        target = torch.tensor([[0.0, 100.0, 300.0, 600.0]])
        actual = _align_pitch(source, target, FilePitch("auto", 120))
        torch.testing.assert_close(actual, torch.tensor([[1e-5, 150.0, 300.0, 600.0]]))

    @unittest.skipUnless(find_spec("torch"), "requires the model runtime")
    def test_auto_pitch_reports_median_alignment_in_tenths(self):
        import torch

        source = torch.tensor([[0.0, 100.0, 200.0, 400.0]])
        target = torch.tensor([[0.0, 100.0, 300.0, 600.0]])
        self.assertEqual(_auto_pitch_tenths(source, target), 70)
        self.assertIsNone(_auto_pitch_tenths(torch.tensor([[0.0, 0.5]]), target))
        self.assertIsNone(_auto_pitch_tenths(source, torch.tensor([[0.0, 0.5]])))

    def test_cancelled_or_invalid_audio_does_not_load_models(self):
        root = Path.cwd()
        engine = SeedVcEngine(SeedVcPaths(root, root, root, root / "speaker.bin"))
        engine.warmup = Mock()
        cancelled = Event()
        cancelled.set()
        self.assertIsNone(engine.convert(np.ones(1), 48000, root / "missing.wav", cancelled))
        cancelled.clear()
        with self.assertRaises(ValueError):
            engine.convert(np.array([np.nan]), 48000, root / "missing.wav", cancelled)
        engine.warmup.assert_not_called()

    def test_cancelled_render_waits_for_in_flight_cuda_work(self):
        torch = Mock()
        torch.random.fork_rng.return_value = nullcontext()
        torch.inference_mode.return_value = nullcontext()
        librosa = Mock()
        target = np.ones(44100, dtype=np.float32)
        librosa.load.return_value = (target, 44100)
        librosa.resample.return_value = target
        with TemporaryDirectory() as directory, patch.dict(sys.modules, {"torch": torch, "librosa": librosa}):
            root = Path(directory)
            reference = root / "reference.wav"
            reference.touch()
            engine = SeedVcEngine(SeedVcPaths(root, root, root, root / "speaker.bin"), sentence_mode=True)
            with patch.object(engine, "warmup", return_value=True), patch.object(engine, "_render", side_effect=_Cancelled):
                self.assertIsNone(engine.convert(target, 44100, reference, Event()))

        torch.cuda.current_stream.return_value.synchronize.assert_called_once_with()

    def test_reference_features_are_reused_only_in_the_current_sentence_session(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "reference.wav"
            reference.write_bytes(b"voice")
            paths = SeedVcPaths(root, root, root, root / "speaker.bin")
            for sentence_mode in (True, False):
                with self.subTest(sentence_mode=sentence_mode):
                    engine = SeedVcEngine(paths, sentence_mode=sentence_mode)
                    with patch.object(engine, "_prepare_reference", side_effect=lambda *_: object()) as prepare:
                        cancel = Event()
                        first = engine._reference_features(Mock(), reference, cancel)
                        next_sentence = engine._reference_features(Mock(), reference, cancel)
                        self.assertEqual(next_sentence is first, sentence_mode)
                        reference.write_bytes(reference.read_bytes() + b"!")
                        edited = engine._reference_features(Mock(), reference, cancel)
                        self.assertIsNot(edited, next_sentence)
                        engine.reset()
                        self.assertIsNot(engine._reference_features(Mock(), reference, cancel), edited)
                        self.assertEqual(prepare.call_count, 3 if sentence_mode else 4)

    def test_long_pitch_extraction_retains_each_frame_once(self):
        class TestWave:
            device = "cpu"

            def __init__(self, data):
                self.data = data

            def numel(self):
                return self.data.size

            def __getitem__(self, key):
                return self.data[key]

        samples = np.arange(61 * 16000 + 91)
        waveform = TestWave(samples)
        tensor = Mock()
        tensor.from_numpy.side_effect = lambda array: Mock(to=lambda device: array)
        model = Mock()
        model.infer_from_audio.side_effect = lambda segment, thred: segment[::160]
        pitch = _infer_f0(tensor, model, waveform, Event())
        np.testing.assert_array_equal(pitch[0], samples[::160])
        self.assertEqual(model.infer_from_audio.call_count, 4)

    def test_bundled_model_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            weights = root / "models/base/seed-vc-v1-base"
            weights.mkdir(parents=True)
            paths = SeedVcPaths.for_app(root)
            self.assertEqual(paths.weights, weights)
            self.assertEqual(paths.whisper, weights / "whisper-small")
            self.assertEqual(paths.speaker, root / "models/base/seed-vc-v1-base/campplus_cn_common.bin")
            self.assertEqual(paths.upstream, root / "worker/runtime/seed-vc")
