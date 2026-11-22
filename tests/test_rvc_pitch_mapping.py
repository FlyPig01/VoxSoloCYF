from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from voxsolo.backend.engines.pitch import DriftSettings, PitchDrift, PitchMapping, map_rmvpe_pitch
from voxsolo.backend.engines.rvc import IndexAudit, RvcEngine


def semitones(hz):
    return 12 * np.log2(hz)


def frequency(value):
    return 2 ** (value / 12)


class PitchMappingTests(TestCase):
    def test_center_and_width_change_independently_without_reversing_source_contour(self):
        center = semitones(140)
        values = np.linspace(center - 12, center + 12, 257)
        width_only = PitchMapping(center, center, 0.65, 1.15)
        shifted = PitchMapping(center, center + 6, 0.65, 1.15)
        mapped = width_only.map_semitones(values)

        self.assertAlmostEqual(mapped[128], center)
        self.assertLess(center - mapped[0], 12)
        self.assertGreater(mapped[-1] - center, 12)
        self.assertTrue(np.all(np.diff(mapped) > 0))
        self.assertAlmostEqual(np.diff(mapped)[127] / np.diff(values)[127], 1.0, places=3)
        np.testing.assert_allclose(shifted.map_semitones(values) - mapped, 6)

    def test_unit_width_path_matches_pinned_interpolation_and_formant_correction(self):
        f0 = np.array([0, 130.5, 0, 170.2, 0], dtype=np.float32)
        expected = f0.copy()
        unvoiced = expected == 0
        expected[unvoiced] = np.interp(np.where(unvoiced)[0], np.where(~unvoiced)[0], expected[~unvoiced])
        expected *= 2 ** ((6 - 0.5) / 12)

        mapping = PitchMapping(semitones(140), semitones(140) + 6)
        np.testing.assert_array_equal(map_rmvpe_pitch(f0, mapping, -0.5), expected)
        np.testing.assert_array_equal(f0, [0, np.float32(130.5), 0, np.float32(170.2), 0])
        np.testing.assert_array_equal(map_rmvpe_pitch(np.zeros(8), mapping, -0.5), np.zeros(8))

    def test_adapter_uses_pinned_quantizer_for_both_pitch_streams_and_restores_legacy(self):
        class Converter:
            def get_f0_rmvpe(self, audio, key):
                return "legacy"

        engine = RvcEngine.__new__(RvcEngine)
        engine.pitch = 6
        engine.model_info = {"f0": True}
        engine.converter = Converter()
        engine.converter.change_key = Mock()
        engine.converter.model_rmvpe = SimpleNamespace(infer_from_audio=Mock(return_value=np.array([140.0])))
        engine.converter.get_f0_post = Mock(side_effect=lambda hz: ("coarse", hz))
        mapping = PitchMapping(semitones(140), semitones(140) + 6)

        engine.set_pitch_mapping(mapping)
        engine.converter.change_key.assert_called_with(0)
        audio = np.zeros(160)
        coarse, continuous = engine.converter.get_f0_rmvpe(audio, -0.5)
        engine.converter.model_rmvpe.infer_from_audio.assert_called_once_with(audio, thred=0.03)
        engine.converter.get_f0_post.assert_called_once()
        self.assertEqual(coarse, "coarse")
        self.assertAlmostEqual(continuous[0], 140 * 2 ** (5.5 / 12))

        engine.set_pitch_mapping(None)
        engine.converter.change_key.assert_called_with(6)
        self.assertEqual(engine.converter.get_f0_rmvpe(audio, 6), "legacy")

    def test_retrieval_diagnostics_are_opt_in_and_reset_without_resetting_audit(self):
        distances = np.array([[9, 10], [2, 10]], dtype=np.float32)
        ids = np.array([[1, 2], [3, 4]])
        index = SimpleNamespace(ntotal=5, search=Mock(return_value=(distances, ids)))
        audit = IndexAudit(index, np)
        query = np.ones((2, 4))
        audit.search(query, 2)
        self.assertEqual(audit.geometry_diagnostics()["query_rows"], 0)

        audit.set_geometry_diagnostics(True)
        audit.search(query, 2)
        stats = audit.geometry_diagnostics()
        self.assertEqual(stats["query_rows"], 2)
        self.assertEqual(stats["near_ties"], 1)
        self.assertAlmostEqual(stats["mean_distance_ratio"], 0.55)
        audit.set_geometry_diagnostics(False)
        self.assertEqual(audit.successes, 2)
        self.assertIsNone(audit.geometry_diagnostics()["mean_distance_ratio"])


class PitchDriftTests(TestCase):
    def setUp(self):
        self.center = semitones(140)
        self.settings = DriftSettings(self.center - 1, self.center + 1, window_seconds=0.2,
                                      min_salience=0.2, gap_seconds=0.1)
        self.drift = PitchDrift(PitchMapping(self.center, self.center + 6), self.settings)

    def send_frames(self, start, stop, *, delta=3.0, salience=0.5):
        count = stop - start + 4
        return self.drift.corrections(np.full(count, frequency(self.center + delta)),
                                      np.full(count, salience), start - 3)

    def test_debounce_rejects_short_peak_and_slews_for_sustained_register_change(self):
        first = self.send_frames(0, 20)
        self.assertTrue(np.all(first == 0))
        second = self.send_frames(20, 40, delta=0)
        self.assertTrue(np.all(second == 0))
        third = self.send_frames(40, 60)
        self.assertTrue(np.all(third == 0))
        fourth = self.send_frames(60, 80)
        self.assertLess(fourth[-2], 0)
        self.assertEqual(fourth[-2], -0.003)
        self.assertEqual(self.drift.goal, -1.5)
        final = self.send_frames(80, 110)
        self.assertTrue(np.all(np.abs(np.diff(final[:-1])) <= 0.003001))

    def test_overlap_reuses_frame_offsets_without_sampling_or_updating_twice(self):
        self.send_frames(0, 40)
        first = self.send_frames(40, 70)
        observed = self.drift.voiced_frames
        latest = self.drift.offset
        repeated = self.send_frames(60, 70, delta=-3)
        np.testing.assert_array_equal(repeated, first[-len(repeated):])
        self.assertEqual(self.drift.voiced_frames, observed)
        self.assertEqual(self.drift.offset, latest)
        self.send_frames(65, 85)
        self.assertEqual(self.drift.voiced_frames, observed + 15)

    def test_low_confidence_freezes_and_overload_retreat_slews(self):
        self.send_frames(0, 60, salience=0.1)
        self.assertEqual(self.drift.voiced_frames, 0)
        self.assertEqual(self.drift.offset, 0)
        self.send_frames(60, 150)
        last_offset = self.drift.offset
        self.assertLess(last_offset, 0)
        self.send_frames(150, 180, salience=0)
        self.assertEqual(self.drift.offset, last_offset)
        self.drift.retreat()
        self.send_frames(180, 181)
        self.assertAlmostEqual(self.drift.offset, last_offset + self.settings.slew / 100)
        self.send_frames(181, 260)
        self.assertEqual(self.drift.offset, 0)
        self.assertTrue(self.drift.diagnostics()["budget_limited"])
