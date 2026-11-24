from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from voxsolo.backend.engines.seed_vc_tiny import _TinyStream
from voxsolo.backend.engines.tiny_output_protection import TinyOutputProtection


class SeedVcTinyTests(unittest.TestCase):
    def test_output_protection_preserves_weak_onset_and_limits_across_blocks(self):
        block = 8640
        samples = np.arange(3 * block)
        tone = np.sin(2 * np.pi * samples / 120).astype(np.float32)
        source = np.zeros_like(tone)
        onset = block - 480
        source[onset:onset + 480] = tone[onset:onset + 480] * 0.01
        source[block:2 * block] = tone[block:2 * block] * 0.2
        converted = tone * 0.1
        converted[block + 120] = 1.5
        protection = TinyOutputProtection()

        output = np.concatenate([
            protection.process(source[start:start + block], converted[start:start + block])
            for start in range(0, len(source), block)
        ])
        self.assertEqual(len(output), len(source))
        self.assertEqual(output.dtype, np.float32)
        self.assertTrue(np.all(output[:480] == 0))
        start = onset + protection.delay_frames
        self.assertGreater(float(np.max(np.abs(output[start:start + 480]))), 0.001)
        self.assertLessEqual(float(np.max(np.abs(output))), 0.95 + 1e-6)

        protection.reset()
        np.testing.assert_array_equal(protection.process(source, converted), output)

    def test_limits_normalization_gain_only_for_quiet_live_input(self):
        stream = object.__new__(_TinyStream)
        stream.device = "cpu"
        stream.content_encoder = Mock()
        quiet = np.array([0.0001, -0.0001], dtype=np.float32)
        normal = quiet * 100

        for samples, live_input, expected_gain_limit in ((quiet, True, True), (quiet, False, False),
                                                          (normal, True, False)):
            with self.subTest(live_input=live_input, expected_gain_limit=expected_gain_limit):
                values = Mock()
                batch = Mock(input_values=values)
                batch.to.return_value = batch
                stream.feature_extractor = Mock(return_value=batch)
                waveform = Mock()
                waveform.cpu.return_value = SimpleNamespace(numpy=lambda: samples)
                stream._encode(waveform, limit_source_gain=live_input)
                if expected_gain_limit:
                    values.mul_.assert_called_once()
                    self.assertGreater(values.mul_.call_args.args[0], 0)
                    self.assertLess(values.mul_.call_args.args[0], 0.2)
                else:
                    values.mul_.assert_not_called()


if __name__ == "__main__":
    unittest.main()
