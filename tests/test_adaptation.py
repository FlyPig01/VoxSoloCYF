"""Regression checks for joint fitting and the independent quality gate."""

from dataclasses import replace
from threading import Event
import unittest

import numpy as np

from voxsolo.backend.adaptation import (
    AdaptationBounds,
    AdaptationMeasurement,
    AdaptationParameters,
    AdaptationTarget,
    VowelWindow,
    f0_percentiles,
    initial_parameters,
    measure_rendered,
    solve_adaptation,
)
from voxsolo.backend.calibration import RATE


class AdaptationTests(unittest.TestCase):
    def test_initial_coordinates_separate_center_and_two_widths(self):
        baseline = AdaptationParameters(0, formant=0.5, index_rate=0.25)
        target = AdaptationTarget((70, 74, 80))
        result = initial_parameters((63, 68, 73), target, baseline)
        self.assertEqual(result, AdaptationParameters(6, 0.8, 1.2, 0.5, 0.25))

    def test_joint_solver_probes_interactions_and_verifies_held_out_segment(self):
        baseline = AdaptationParameters(0, index_rate=0.3)
        target = AdaptationTarget((69, 72, 75), {"a": (500, 1300, 2400)})
        bounds = AdaptationBounds(pitch=(0, 0), width_high=(1, 1), index_rate=(0.3, 0.3))
        calls = []

        def oracle(parameters, segments):
            calls.append((parameters, segments))
            width = parameters.width_low - 1
            formant = parameters.formant
            # Both isolated changes have adverse side effects. Combining them
            # improves bandwidth without pushing the vowel spectrum further away.
            isolated = abs(width * 6.25 - formant * 2)
            combined = 6 * min(max(width, 0), max(formant, 0))
            f0 = (70 + isolated - combined, 72, 75)
            return tuple(AdaptationMeasurement(
                f0, {"a": (500, 1300, 2400)}, content_error=0,
                low_similarity_fraction=0.1, contour_error_st=0.2,
            ) for _ in segments)

        result = solve_adaptation(baseline, target, ("tune",), ("held",), oracle, bounds=bounds, max_trials=15)
        self.assertEqual(result.status, "adapted")
        self.assertGreater(result.parameters.width_low, 1)
        self.assertGreater(result.parameters.formant, 0)
        self.assertIn((result.parameters, ("held",)), calls)
        self.assertLessEqual(len(calls), 15)

    def test_held_out_content_degradation_keeps_validated_baseline(self):
        baseline = AdaptationParameters(0)
        start = AdaptationParameters(3)
        target = AdaptationTarget((71, 74, 77))

        def oracle(parameters, segments):
            return tuple(AdaptationMeasurement(
                (68 + parameters.pitch, 71 + parameters.pitch, 74 + parameters.pitch),
                content_error=0.25 if segment == "holdout" and parameters.pitch != 0 else 0.0,
                missing_voiced_fraction=0.03,
            ) for segment in segments)

        result = solve_adaptation(start, target, ("tuning",), ("holdout",), oracle, baseline=baseline, max_trials=16)
        self.assertEqual(result.status, "fallback")
        self.assertEqual(result.parameters, baseline)
        self.assertIn("holdout_no_material_improvement", result.reasons)
        self.assertTrue(any(trial.stage == "validation" for trial in result.trials))

    def test_unmeasured_axes_stay_at_baseline_and_cancellation_returns_it(self):
        baseline = AdaptationParameters(0, formant=0.25, index_rate=0.3)
        start = replace(baseline, pitch=2, formant=2, index_rate=0.9)
        target = AdaptationTarget((70, 73, 76), {"a": (500, 1300, 2400)})
        cancel = Event()

        def oracle(parameters, segments):
            self.assertEqual(parameters.formant, baseline.formant)
            self.assertEqual(parameters.index_rate, baseline.index_rate)
            if parameters != baseline:
                cancel.set()
            return (AdaptationMeasurement((68 + parameters.pitch, 71 + parameters.pitch, 74 + parameters.pitch)),)

        result = solve_adaptation(start, target, ("tuning",), ("holdout",), oracle, baseline=baseline, cancel=cancel)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.parameters, baseline)

    def test_measurement_uses_rendered_signal_voicing_and_vowel_window(self):
        timeline = np.arange(RATE * 2, dtype=np.float64) / RATE
        envelope = 0.05 + 0.02 * np.sin(timeline * 14) + 0.012 * np.cos(timeline * 27)
        source = envelope * np.sin(2 * np.pi * 125 * timeline)
        output = envelope * np.sin(2 * np.pi * 200 * timeline)
        measurement = measure_rendered(source, output, vowel_windows=(VowelWindow("a", 0.5, 0.8),))
        self.assertEqual(measurement.reasons, ())
        self.assertAlmostEqual(measurement.source_f0_st[1], 12 * np.log2(125), delta=0.2)
        self.assertAlmostEqual(measurement.f0_st[1], 12 * np.log2(200), delta=0.2)
        self.assertEqual(len(measurement.vowel_formants_hz["a"]), 3)
        self.assertLess(measurement.missing_voiced_fraction, 0.01)
        self.assertIsNone(f0_percentiles([0] * 100 + [100] * 29))
