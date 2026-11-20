"""Audition level and memory lifecycle checks; no devices or private audio open."""

from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

from voxsolo.backend.main import Worker
from voxsolo.backend.session import preview


def tone(rms, seconds=1):
    time = np.arange(int(preview.RATE * seconds)) / preview.RATE
    return (rms * np.sqrt(2) * np.sin(2 * np.pi * 200 * time)).astype(np.float32)


def rms(samples):
    return float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))


class PlaybackLevelTests(unittest.TestCase):
    def test_quiet_speech_gains_at_least_six_db_and_ignores_pauses(self):
        speech = tone(.01)
        padded = np.concatenate((np.zeros(preview.RATE), speech, np.zeros(preview.RATE)))
        before = padded.copy()
        result = preview.prepare_playback(padded)
        gain_db = 20 * np.log10(rms(result[preview.RATE:2 * preview.RATE]) / rms(speech))
        self.assertGreaterEqual(gain_db, 6)
        self.assertLessEqual(gain_db, 18.00001)
        np.testing.assert_array_equal(result[:preview.RATE], 0)
        np.testing.assert_array_equal(padded, before)
        np.testing.assert_allclose(result[preview.RATE:2 * preview.RATE],
                                   preview.prepare_playback(speech), rtol=1e-6)

    def test_original_and_converted_reach_same_active_level(self):
        original = tone(.04)
        converted = tone(.09)
        original_play = preview.prepare_playback(original)
        converted_play = preview.prepare_playback(converted)
        self.assertAlmostEqual(20 * np.log10(rms(original_play)), -18, places=5)
        self.assertAlmostEqual(rms(original_play), rms(converted_play), places=7)

    def test_isolated_peak_is_protected_without_clipping(self):
        samples = tone(.01)
        samples[len(samples) // 2] = 1.0
        result = preview.prepare_playback(samples)
        self.assertTrue(np.isfinite(result).all())
        self.assertLessEqual(float(np.max(np.abs(result))), 10 ** (-1 / 20))
        # A constant gain preserves the waveform, including the isolated peak.
        np.testing.assert_allclose(result, samples * result[len(samples) // 2], atol=1e-7)

    def test_silence_and_noise_floor_are_not_amplified(self):
        for samples in (np.zeros(preview.RATE, dtype=np.float32), tone(1e-5),
                        np.empty(0, dtype=np.float32)):
            with self.subTest(length=len(samples), level=rms(samples) if len(samples) else 0):
                result = preview.prepare_playback(samples)
                self.assertIsNot(result, samples)
                np.testing.assert_array_equal(result, samples)

    def test_invalid_pcm_is_rejected(self):
        for samples in (np.array([np.nan]), np.array([np.inf]), np.zeros((2, 2))):
            with self.subTest(samples=samples), self.assertRaises(ValueError):
                preview.prepare_playback(samples)

    def test_play_sends_adjusted_copy_to_callback(self):
        original = tone(.01, seconds=.1)
        before = original.copy()

        class FakeAudio:
            @contextmanager
            def playback(self, device, fill):
                self.output = np.empty(len(original) + 32, dtype=np.float32)
                fill(self.output, False)
                yield SimpleNamespace(active=True, latency=0)

        audio = FakeAudio()
        preview.play(audio, 2, original, Event())
        np.testing.assert_array_equal(original, before)
        np.testing.assert_allclose(audio.output[:len(original)], preview.prepare_playback(original))
        np.testing.assert_array_equal(audio.output[len(original):], 0)

    def test_conversion_receives_unadjusted_pcm(self):
        original = tone(.01, seconds=.1)
        before = original.copy()
        engine = mock.Mock()
        engine.process.side_effect = lambda block: block.copy()
        preview.convert(original, engine, 160, Event())
        np.testing.assert_array_equal(original, before)
        np.testing.assert_array_equal(engine.process.call_args_list[0].args[0][:len(original)], original)


class PreviewLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.outbox_patch = mock.patch("voxsolo.backend.main.Outbox")
        self.outbox_patch.start()
        self.addCleanup(self.outbox_patch.stop)
        self.com_patch = mock.patch("voxsolo.backend.audio.wasapi.com_apartment", side_effect=nullcontext)
        self.com_patch.start()
        self.addCleanup(self.com_patch.stop)
        audio = SimpleNamespace(devices=lambda: {"inputs": [{"id": 1, "name": "Test microphone"}],
                                                "outputs": [{"id": 2, "name": "Test headphones"}]})
        directory = TemporaryDirectory(prefix="voxsolo-preview-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.worker = Worker(self.root, audio, mock.Mock())
        self.worker.get_engine = mock.Mock(return_value=mock.Mock())
        self.events = []
        self.worker.emit = lambda event, data: self.events.append((event, data))
        self.worker.samples = {"original": tone(.01), "converted": tone(.02)}

    def record(self):
        self.worker.dispatch("record", {"input": 1, "block_ms": 160})
        self.worker.job.join(3)
        self.assertFalse(self.worker.job.is_alive())

    def statuses(self):
        return [data for event, data in self.events if event == "status"]

    def test_rerecord_clears_old_samples_before_loading_and_publishes_new_samples(self):
        original, converted = tone(.03), tone(.04)

        def capture(*args):
            self.assertEqual(self.worker.samples, {})
            return original

        with mock.patch.object(preview, "record", side_effect=capture), \
                mock.patch.object(preview, "convert", return_value=converted) as convert:
            self.record()
        self.assertFalse(self.statuses()[0]["has_preview"])
        self.assertTrue(self.statuses()[-1]["has_preview"])
        self.assertIs(convert.call_args.args[0], original)
        self.assertIs(self.worker.samples["original"], original)
        self.assertIs(self.worker.samples["converted"], converted)

    def test_failed_rerecord_does_not_restore_previous_samples(self):
        with mock.patch.object(preview, "record", side_effect=RuntimeError("synthetic capture failure")), \
                self.assertLogs("voxsolo.worker", level="ERROR"):
            self.record()
        self.assertEqual(self.worker.samples, {})
        self.assertEqual(self.statuses()[-1]["state"], "error")
        self.assertFalse(any(status["has_preview"] for status in self.statuses()))

    def test_cancelled_conversion_does_not_publish_a_result(self):
        def convert(*args):
            self.worker.cancelled.set()
            return tone(.02)

        with mock.patch.object(preview, "record", return_value=tone(.01)), \
                mock.patch.object(preview, "convert", side_effect=convert):
            self.record()
        self.assertEqual(self.worker.samples, {})
        self.assertFalse(any(status["has_preview"] for status in self.statuses()))

    def test_rejected_rerecord_preserves_current_samples(self):
        samples = self.worker.samples
        self.worker.job = SimpleNamespace(is_alive=lambda: True)
        with self.assertRaises(RuntimeError):
            self.worker.dispatch("record", {"input": 1})
        self.assertIs(self.worker.samples, samples)
        self.assertTrue(self.worker.samples)
        self.assertEqual(self.events, [])

    def test_explicit_save_writes_original_pcm_without_playback_gain(self):
        before = {name: samples.copy() for name, samples in self.worker.samples.items()}
        self.assertEqual(list(self.root.iterdir()), [])
        result = self.worker.dispatch("save", {})
        directory = Path(result["path"])
        self.assertEqual(directory, self.root / "data/recordings")
        self.assertEqual(len(list(directory.glob("*.wav"))), 2)
        for name, expected in before.items():
            files = list(directory.glob(f"*-{name}.wav"))
            self.assertEqual(len(files), 1)
            actual, rate = sf.read(files[0], dtype="float32")
            self.assertEqual(rate, preview.RATE)
            np.testing.assert_allclose(actual, expected, atol=1 / 32768, rtol=0)
            np.testing.assert_array_equal(self.worker.samples[name], expected)
            self.assertGreater(rms(preview.prepare_playback(expected)), rms(actual) * 2)

    def test_record_play_and_rerecord_create_no_files_by_default(self):
        @contextmanager
        def playback(device, fill):
            target = np.empty(preview.RATE + 32, dtype=np.float32)
            fill(target, False)
            yield SimpleNamespace(active=True, latency=0)

        self.worker.audio.playback = playback
        with mock.patch.object(preview, "record", return_value=tone(.01)), \
                mock.patch.object(preview, "convert", return_value=tone(.02)):
            self.record()
            self.assertEqual(list(self.root.iterdir()), [])
            for kind in ("original", "converted"):
                self.worker.dispatch("play", {"kind": kind, "output": 2})
                self.worker.job.join(3)
                self.assertFalse(self.worker.job.is_alive())
                self.assertEqual(list(self.root.iterdir()), [])
            self.record()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_save_requires_idle_worker_and_existing_samples(self):
        self.worker.job = SimpleNamespace(is_alive=lambda: True)
        with self.assertRaisesRegex(RuntimeError, "请先停止"):
            self.worker.dispatch("save", {})
        self.worker.job = None
        self.worker.samples.clear()
        with self.assertRaisesRegex(ValueError, "请先录制"):
            self.worker.dispatch("save", {})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_worker_shutdown_releases_samples(self):
        self.worker.disconnected.set()
        self.worker.run()
        self.assertEqual(self.worker.samples, {})
        self.worker.outbox.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
