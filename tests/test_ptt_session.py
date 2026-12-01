from threading import Event, Thread
from unittest.mock import Mock
import unittest

import numpy as np

from voxsolo.backend.audio.wasapi import RATE
from voxsolo.backend.ptt_key import PttKey
from voxsolo.backend.session.ptt import PttSession, SegmentedOutput
from voxsolo.shared.ptt_key import normalize_key


class SegmentedPttTests(unittest.TestCase):
    def test_key_names_are_normalized(self):
        self.assertEqual(normalize_key("f8"), "F8")
        self.assertEqual(normalize_key("ctrl + shift + f8"), "CTRL+SHIFT+F8")
        self.assertEqual(PttKey("Ctrl+F8").label, "CTRL+F8")
        with self.assertRaises(ValueError):
            PttKey("not-a-key")
        with self.assertRaises(ValueError):
            PttKey("Ctrl+Shift")

    def test_segmented_output_plays_all_and_finishes_after_close(self):
        cancel = Event()
        sink = SegmentedOutput(cancel)
        sink.add(np.array([0.1, 0.2, 0.3], dtype=np.float32))
        target = np.empty(8, dtype=np.float32)
        sink.fill(target, False, 1.0)
        np.testing.assert_allclose(target[:3], [0.1, 0.2, 0.3])
        np.testing.assert_array_equal(target[3:], 0)
        sink.close()
        sink.fill(target, False, 1.1)
        self.assertTrue(sink.finished.is_set())

    def test_silence_cut_lands_in_a_pause(self):
        session = PttSession(None, None, Event(), Mock())
        samples = 8 * RATE
        session.pcm = np.zeros(samples, dtype=np.float32)
        session.pcm[1 * RATE:4 * RATE] = 0.02
        session.pcm[5 * RATE:8 * RATE] = 0.02
        cut = session._silence_cut(0, samples, int(6 * RATE))
        self.assertIsNotNone(cut)
        self.assertGreaterEqual(cut, 3 * RATE)
        self.assertGreaterEqual(cut, 4 * RATE)
        self.assertLessEqual(cut, 5 * RATE)

    def test_worker_converts_before_release(self):
        cancel = Event()
        converted = []
        session = PttSession(None, lambda pcm: (converted.append(len(pcm)), pcm.copy())[1], cancel, Mock())
        session.capture_end = 0.0
        session.press(0.0)
        data = np.full(8 * RATE, 0.02, dtype=np.float32)
        data[4 * RATE:5 * RATE] = 0.0
        session.receive(data, False, 0.0)
        session.worker = Thread(target=session._worker, daemon=True)
        session.worker.start()
        first = session.ready.get(timeout=2)
        self.assertGreater(len(first), 0)
        self.assertGreater(session.segments_made, 0)
        session.release(8.0)
        session.capture_drained.set()
        session.worker.join(2)
        self.assertTrue(session.done.is_set())

    def test_lowest_energy_cut_respects_minimum(self):
        session = PttSession(None, None, Event(), Mock())
        samples = 8 * RATE
        session.pcm = np.full(samples, 0.05, dtype=np.float32)
        session.pcm[4 * RATE:4 * RATE + 100] = 0.0
        cut = session._lowest_energy_cut(0, samples, int(6 * RATE))
        self.assertGreaterEqual(cut, 3 * RATE)
        self.assertLessEqual(cut, 6 * RATE)


if __name__ == "__main__":
    unittest.main()
