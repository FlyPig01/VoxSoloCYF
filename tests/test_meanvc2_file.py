from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

import numpy as np

from voxsolo.backend.engines.meanvc2 import MeanVcPaths
from voxsolo.backend.engines.meanvc2_file import (
    ANALYSIS_WINDOW_SAMPLES, FRAME_SAMPLES, LOOKAHEAD_FRAMES, MODEL_RATE, VOCOS_TAIL_FRAMES,
    MeanVcFileEngine, _fit_source,
)


class MeanVcFileTests(unittest.TestCase):
    def test_padding_preserves_short_and_partial_synthesis_windows(self):
        for frames in (1, 400, 1920, 2560, 2561):
            with self.subTest(frames=frames):
                samples = np.linspace(-0.5, 0.5, frames, dtype=np.float32)
                padded, output_frames = _fit_source(samples, MODEL_RATE, 19, 16, LOOKAHEAD_FRAMES)
                analysis_frames = (len(padded) - ANALYSIS_WINDOW_SAMPLES) // FRAME_SAMPLES + 1
                available = len(range(0, analysis_frames - 19 + 1, 16)) * 16
                self.assertGreaterEqual(available, output_frames + LOOKAHEAD_FRAMES)
                self.assertLess(available, output_frames + LOOKAHEAD_FRAMES + 16)
                self.assertEqual(output_frames, (frames + FRAME_SAMPLES - 1) // FRAME_SAMPLES + VOCOS_TAIL_FRAMES)
                np.testing.assert_array_equal(padded[:frames], samples)
                self.assertTrue(np.all(padded[frames:] == 0))

    def test_invalid_embedding_and_early_cancellation_skip_model_loading(self):
        with TemporaryDirectory(prefix="voxsolo-meanvc-file-test-") as directory:
            root = Path(directory)
            engine = MeanVcFileEngine(MeanVcPaths(root, root, "120ms"))
            source = np.ones(400, dtype=np.float32)
            cancel = Event()
            cancel.set()
            self.assertIsNone(engine.convert(source, 48000, root / "missing.npy", cancel))
            self.assertFalse(engine.warmup(cancel))

            cancel.clear()
            speaker = root / "speaker.npy"
            np.save(speaker, np.full((1, 256), np.nan, dtype=np.float32))
            with self.assertRaisesRegex(ValueError, "音色特征无效"):
                engine.convert(source, 48000, speaker, cancel)
