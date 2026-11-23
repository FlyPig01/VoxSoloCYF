from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from voxsolo.backend.engines.seed_vc_tiny import _TinyStream


class SeedVcTinyTests(unittest.TestCase):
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
