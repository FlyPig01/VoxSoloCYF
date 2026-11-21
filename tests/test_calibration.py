from threading import Event
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from voxsolo.backend.calibration import CalibrationClip, run_calibration


class CalibrationTests(TestCase):
    def setUp(self):
        positions = np.arange(48000, dtype=np.float32) / 48000
        amplitude = 0.05 + 0.04 * np.sin(2 * np.pi * 3 * positions)
        self.pcm = (amplitude * np.sin(2 * np.pi * 180 * positions)).astype(np.float32)
        self.cancel = Event()

    def test_identical_previews_are_combined_and_holdout_is_limited(self):
        engine = Mock(block_frames=7680, block_ms=160, algorithm_hold_frames=0)
        engine.process.side_effect = np.copy
        progress = Mock()
        clips = [CalibrationClip(self.pcm, "你好")]
        result = run_calibration(clips, clips, Mock(return_value=engine), pitch=5, index_rate=0.3,
                                 cancel=self.cancel, progress=progress, recognize=lambda _: "你好")

        self.assertEqual(result.status, "needs_listening")
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual([row["stage"] for row in result.trials], ["initial"] * 6 + ["adjusted"] * 4 + ["holdout"] * 2)
        progress.assert_called_with(12, 12)

    def test_cancel_stops_render_and_returns_no_candidate(self):
        engine = Mock(block_frames=7680, block_ms=160, algorithm_hold_frames=0)
        engine.process.side_effect = lambda block: (self.cancel.set(), block)[1]
        clips = [CalibrationClip(self.pcm)]
        result = run_calibration(clips, clips, Mock(return_value=engine), pitch=5, index_rate=0,
                                 cancel=self.cancel)

        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.candidates, ())
        engine.process.assert_called_once()

    def test_interactive_search_loads_engine_once_and_keeps_index_available(self):
        engine = Mock(block_frames=7680, block_ms=160, algorithm_hold_frames=0)
        engine.process.side_effect = np.copy
        build = Mock(return_value=engine)
        clips = [CalibrationClip(self.pcm)]
        result = run_calibration(clips, clips, build, pitch=5, index_rate=0.3,
                                 cancel=self.cancel, quick=True)

        self.assertEqual([row["stage"] for row in result.trials], ["initial"] * 4 + ["adjusted"] * 2 + ["holdout"] * 2)
        build.assert_called_once()
        self.assertEqual(build.call_args.args[0].index_rate, 0.3)
        self.assertEqual({call.kwargs["index_rate"] for call in engine.configure_calibration.call_args_list}, {0.0, 0.3})

    def test_silence_is_rejected_before_loading_rvc(self):
        build_engine = Mock()
        source = [CalibrationClip(np.zeros_like(self.pcm))]
        result = run_calibration(source, source, build_engine, pitch=5, index_rate=0.3,
                                 cancel=self.cancel)

        self.assertEqual(result.status, "invalid_source")
        self.assertIn("source_near_mute", result.reasons)
        build_engine.assert_not_called()
