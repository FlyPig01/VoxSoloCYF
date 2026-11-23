from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock

import numpy as np

from voxsolo.backend.engines.seed_vc import SeedVcEngine, SeedVcPaths, _infer_f0


class SeedVcFileTests(unittest.TestCase):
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
            self.assertEqual(paths.speaker, root / "models/base/seed-vc-v1-tiny/campplus_cn_common.bin")
            self.assertEqual(paths.upstream, root / "worker/runtime/seed-vc")
