"""Checks for reproducible voice conversion screening and character error counts."""

import json
import unittest

import numpy as np

from voxsolo.backend.voice_quality import compare_transcripts, evaluate_voice


RATE = 16000


def speech_fixture():
    envelope = np.repeat(np.array([0.0, 0.07, 0.04, 0.1, 0.0, 0.15, 0.06, 0.0,
                                   0.03, 0.1, 0.0, 0.06, 0.08, 0.0, 0.05, 0.11]), RATE // 5)
    return envelope * np.sin(2 * np.pi * np.arange(len(envelope)) * 231 / RATE)


class VoiceQualityTests(unittest.TestCase):
    def test_level_and_alignment_keep_a_good_conversion_pending(self):
        source = speech_fixture()
        candidate = np.pad(source * 0.5, (RATE // 20, 0))
        result = evaluate_voice(source, candidate, RATE)
        self.assertEqual(result["status"], "needs_listening")
        self.assertEqual(result["alignment"]["lag_ms"], 50)
        self.assertEqual(result["alignment"]["dropouts"], [])
        self.assertAlmostEqual(result["candidate"]["peak_dbfs"] - result["source"]["peak_dbfs"], -6.02, places=2)
        self.assertEqual(result["recognition"]["status"], "unavailable")
        json.dumps(result, allow_nan=False)

    def test_rejects_invalid_source_and_faulty_candidate(self):
        source = speech_fixture()
        result = evaluate_voice(np.array([np.inf]), source, RATE)
        self.assertEqual(result["status"], "invalid_source")
        self.assertIn("source_nonfinite", result["reasons"])

        for samples, reason in (([], "candidate_empty"),
                                (np.zeros_like(source), "candidate_near_mute"),
                                (source * 1e-6, "candidate_near_mute"),
                                (np.array([np.nan]), "candidate_nonfinite"),
                                (source * 10, "candidate_full_scale")):
            with self.subTest(reason=reason):
                result = evaluate_voice(source, samples, RATE)
                self.assertEqual(result["status"], "rejected")
                self.assertIn(reason, result["reasons"])
                json.dumps(result, allow_nan=False)

    def test_rejects_aligned_dropout_but_ignores_original_pauses(self):
        source = speech_fixture()
        candidate = source.copy()
        candidate[RATE // 5:2 * RATE // 5] = 0
        result = evaluate_voice(source, candidate, RATE, expected_lag_ms=0)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("candidate_sustained_dropout", result["reasons"])
        self.assertEqual(result["alignment"]["dropouts"], [{"start_ms": 200, "duration_ms": 200}])

    def test_detects_missing_tail_and_retains_quiet_source(self):
        source = speech_fixture() * 0.04
        result = evaluate_voice(source, source[:-RATE * 2 // 5], RATE, expected_lag_ms=0)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("candidate_sustained_dropout", result["reasons"])
        self.assertEqual(result["alignment"]["dropouts"], [{"start_ms": 2800, "duration_ms": 400}])

    def test_ambiguous_alignment_means_review(self):
        source = np.full(RATE, 0.02)
        result = evaluate_voice(source, source * 0.9, RATE)
        self.assertEqual(result["status"], "needs_listening")
        self.assertIn("alignment_uncertain", result["reasons"])


class TranscriptTests(unittest.TestCase):
    def test_normalizes_width_case_and_punctuation(self):
        result = compare_transcripts("第２段。OK", "第2段，ok", "第2段 OK")
        self.assertEqual(result["status"], "measured")
        self.assertEqual(result["candidate"]["cer"], 0)

    def test_localizes_conversion_errors_relative_to_source(self):
        result = compare_transcripts("甲乙丙丁", "甲乙丁", "甲乙丙")
        self.assertEqual(result["source"]["errors"], 1)
        self.assertEqual(result["candidate"]["errors"], 1)
        self.assertEqual(result["new_errors"], 1)
        self.assertIn("recognition_source_disagrees", result["reasons"])

    def test_reports_all_three_edit_types(self):
        result = compare_transcripts("甲乙丙丁戊己庚辛", "甲乙丙丁戊己庚辛", "加甲乙丙戊己壬辛")
        self.assertEqual(result["candidate"], {"substitutions": 1, "deletions": 1,
                                              "insertions": 1, "errors": 3, "cer": 0.375})

    def test_empty_hypothesis_is_not_missing_data_or_a_pass(self):
        result = compare_transcripts("正常说话", "正常说话", " ")
        self.assertEqual(result["candidate"]["cer"], 1)
        self.assertEqual(result["candidate"]["deletions"], 4)
        self.assertIn("recognition_candidate_empty", result["reasons"])
        self.assertEqual(compare_transcripts("正常说话", "正常说话", None)["status"], "unavailable")
        self.assertEqual(compare_transcripts(" 。", "正常说话", "正常说话")["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
