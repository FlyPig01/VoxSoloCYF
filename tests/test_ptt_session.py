from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from voxsolo.backend.audio.wasapi import RATE
from voxsolo.backend.ptt_key import PttKey
from voxsolo.shared.ptt_key import normalize_key
from voxsolo.backend.session.ptt import PttOutput, PttSession


class PttSessionTests(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()
        self.session = PttSession(None, None, self.cancel, Mock())
        self.session.receive(np.zeros(48), False, -0.001)

    def test_release_excludes_samples_even_if_callback_has_already_run(self):
        self.session.press(0)
        data = np.arange(20, dtype=np.float32)
        self.session.receive(data, False, 0)
        self.session.release(7.5 / RATE)
        _, _, utterance, samples = self.session._take()
        self.assertIsNotNone(utterance)
        np.testing.assert_array_equal(samples, data[:8])

    def test_waits_for_capture_through_release(self):
        self.session.press(3.5 / RATE)
        self.session.release(31.5 / RATE)
        self.session.receive(np.arange(20, dtype=np.float32), False, 0)
        self.assertIsNone(self.session._take()[2])
        self.session.receive(np.arange(20, 40, dtype=np.float32), False, 20 / RATE)
        np.testing.assert_array_equal(self.session._take()[3], np.arange(4, 32))

    def test_busy_press_keeps_accepted_recording_intact(self):
        self.session.press(0)
        self.session.receive(np.arange(40, dtype=np.float32), False, 0)
        self.session.release(22.5 / RATE)
        _, _, _, first = self.session._take()
        self.session.press(42.5 / RATE)
        self.session.release(47.5 / RATE)
        rejected, pending, _, _ = self.session._take()
        self.assertTrue(rejected)
        self.assertIsNone(pending)
        np.testing.assert_array_equal(first, np.arange(23))

    def test_short_clip_is_submitted_before_osc_release(self):
        events = []
        control = Mock()
        control.set_muted.side_effect = lambda muted, _cancel: events.append(muted)
        sink = PttOutput(self.cancel)
        pcm = np.array([0.1, 0.2, 0.3], dtype=np.float32)
        target = np.empty(8, dtype=np.float32)
        load = sink.load

        def load_and_play(samples):
            load(samples)
            sink.fill(target, False, 1.0)
            self.assertAlmostEqual(sink.drained_at, 1 + len(pcm) / RATE)
            events.append("played")

        sink.load = load_and_play
        with patch.object(self.cancel, "wait", return_value=False):
            self.session._send([(SimpleNamespace(active=True), sink)], control, pcm, len(pcm))
        self.assertEqual(events, [False, "played", True])
        np.testing.assert_array_equal(target[:3], pcm)
        np.testing.assert_array_equal(target[3:], 0)

    def test_incomplete_conversion_never_opens_the_game_microphone(self):
        control = Mock()
        with self.assertRaisesRegex(RuntimeError, "结果不完整"):
            self.session._send([], control, np.zeros(5, dtype=np.float32), 6)
        control.set_muted.assert_not_called()

    def test_without_vrchat_still_sends_audio(self):
        sink = PttOutput(self.cancel)
        pcm = np.array([0.1, 0.2, 0.3], dtype=np.float32)
        target = np.empty(8, dtype=np.float32)
        sink.load(pcm)
        sink.fill(target, False, 1.0)
        self.assertTrue(sink.finished.is_set())
        np.testing.assert_array_equal(target[:3], pcm)

    def test_key_names_are_normalized(self):
        self.assertEqual(normalize_key("f8"), "F8")
        self.assertEqual(normalize_key("ctrl + shift + f8"), "CTRL+SHIFT+F8")
        self.assertEqual(normalize_key("Shift+Ctrl+F8"), "CTRL+SHIFT+F8")
        self.assertEqual(PttKey("Ctrl+F8").label, "CTRL+F8")
        with self.assertRaises(ValueError):
            PttKey("not-a-key")
        with self.assertRaises(ValueError):
            PttKey("Ctrl+Shift")


if __name__ == "__main__":
    unittest.main()
