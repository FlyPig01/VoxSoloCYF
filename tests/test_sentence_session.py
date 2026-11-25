import unittest
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

import numpy as np

from voxsolo.backend.session.sentence import SentenceSegmenter, SentenceSession


class SentenceSegmenterTests(unittest.TestCase):
    def setUp(self):
        self.segmenter = SentenceSegmenter(48000, 20)
        self.frame = 960

    def tone(self, level=0.2):
        return np.full(self.frame, level, dtype=np.float32)

    def silence(self):
        return np.zeros(self.frame, dtype=np.float32)

    def test_speech_then_silence_makes_one_sentence(self):
        for _ in range(3):
            self.assertEqual(self.segmenter.push(self.silence()), [])
        for _ in range(20):
            self.assertEqual(self.segmenter.push(self.tone()), [])
        sentences = []
        for _ in range(20):
            sentences.extend(self.segmenter.push(self.silence()))
        self.assertEqual(len(sentences), 1)
        sentence = sentences[0]
        self.assertEqual(sentence.index, 0)
        self.assertGreaterEqual(sentence.duration_ms, 750)
        self.assertLessEqual(sentence.duration_ms, 950)
        self.assertTrue(np.isfinite(sentence.samples).all())
        self.assertGreater(float(np.max(np.abs(sentence.samples))), 0.1)

    def test_too_short_speech_is_discarded(self):
        for _ in range(5):
            self.segmenter.push(self.tone())
        for _ in range(20):
            self.assertEqual(self.segmenter.push(self.silence()), [])
        self.assertEqual(self.segmenter.index, 0)
        self.assertFalse(self.segmenter.speaking)

    def test_long_speech_is_cut_at_maximum(self):
        produced = []
        for _ in range(700):
            produced.extend(self.segmenter.push(self.tone()))
        self.assertGreaterEqual(len(produced), 1)
        self.assertGreaterEqual(produced[0].duration_ms, 11900)
        self.assertLessEqual(produced[0].duration_ms, 12100)

    def test_flush_returns_pending_sentence(self):
        for _ in range(20):
            self.segmenter.push(self.tone())
        sentences = self.segmenter.flush()
        self.assertEqual(len(sentences), 1)
        self.assertEqual(sentences[0].index, 0)
        self.assertEqual(self.segmenter.flush(), [])

    def test_preroll_is_included(self):
        for _ in range(5):
            self.segmenter.push(self.silence())
        for _ in range(15):
            self.segmenter.push(self.tone())
        for _ in range(5):
            self.segmenter.push(self.silence())
        sentence = self.segmenter.flush()
        self.assertEqual(len(sentence), 1)
        self.assertGreaterEqual(sentence[0].duration_ms, 450)


class FakeEngine:
    steps = 30

    def __init__(self):
        self.received = []

    def convert(self, pcm, sample_rate, reference, cancel):
        level = float(np.max(np.abs(pcm)))
        self.received.append(round(level, 2))
        return np.full(481, level, dtype=np.float32)

    def memory_stats(self):
        return {}


class FakeStream:
    def __init__(self):
        self.active = False
        self.closed = Event()

    def __enter__(self):
        self.active = True
        return self

    def __exit__(self, *exc):
        self.active = False
        self.closed.set()
        return False


class FakeAudio:
    def __init__(self):
        self.capture_stream = FakeStream()
        self.playback_stream = FakeStream()

    def capture(self, device, consume):
        self.consume = consume
        return self.capture_stream

    def playback(self, device, produce):
        self.produce = produce
        return self.playback_stream

    def send(self, level):
        for level, frames in ((level, 20), (0.0, 22)):
            for _ in range(frames):
                self.consume(np.full(960, level, dtype=np.float32), False)

    def read(self, frames):
        result = np.empty(frames, dtype=np.float32)
        self.produce(result, False)
        return result


class BlockingEngine(FakeEngine):
    def __init__(self, block_level):
        super().__init__()
        self.block_level = block_level
        self.entered = Event()
        self.release = Event()
        self.exited = Event()

    def convert(self, pcm, sample_rate, reference, cancel):
        result = super().convert(pcm, sample_rate, reference, cancel)
        if self.received[-1] == self.block_level:
            self.cancel = cancel
            self.entered.set()
            self.release.wait(5)
            self.exited.set()
        return result


class SentenceSessionTests(unittest.TestCase):
    def start_session(self, engine, cancelled=None):
        events = []
        audio = FakeAudio()
        cancelled = cancelled or Event()
        ready = Event()
        session = SentenceSession(audio, engine, Path("reference.wav"), cancelled,
                                  lambda event, data: events.append((event, data)))
        thread = Thread(target=session.run, args=(1, 2, None, ready.set), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(cancelled.set)
        if isinstance(engine, BlockingEngine):
            self.addCleanup(engine.release.set)
        self.assertTrue(ready.wait(1.5))
        return session, audio, events, thread

    def wait_for(self, condition):
        deadline = monotonic() + 2
        while not condition():
            self.assertLess(monotonic(), deadline)
            sleep(0.005)

    @staticmethod
    def phases(events, phase):
        return [data for event, data in events if event == "sentence" and data["phase"] == phase]

    def read_sentence(self, session, audio, level):
        self.wait_for(lambda: session.stats()["output_queue_frames"] == 481)
        np.testing.assert_allclose(audio.read(480), level)
        np.testing.assert_allclose(audio.read(4), [level, 0, 0, 0])

    def test_status_follows_actual_playback(self):
        session, audio, events, _ = self.start_session(FakeEngine())
        audio.send(0.2)
        self.wait_for(lambda: session.stats()["output_queue_frames"] == 481)
        self.assertFalse(self.phases(events, "playing"))
        np.testing.assert_allclose(audio.read(480), 0.2)
        self.wait_for(lambda: self.phases(events, "playing"))
        self.assertEqual(session.stats()["sentences_played"], 0)
        playing = self.phases(events, "playing")[0]
        self.assertEqual(playing["index"], 0)
        self.assertLess(playing["speech_end_at"], playing["first_output_at"])
        self.assertGreaterEqual(playing["segmentation_ms"], 350)
        self.assertEqual(session.stats()["inference_steps"], 30)
        np.testing.assert_allclose(audio.read(4), [0.2, 0, 0, 0])
        self.wait_for(lambda: len(self.phases(events, "waiting")) == 2)
        self.assertEqual(session.stats()["sentences_played"], 1)

    def test_overflow_discards_oldest_waiting_and_keeps_output_in_order(self):
        engine = BlockingEngine(0.1)
        session, audio, events, _ = self.start_session(engine)
        audio.send(0.1)
        self.assertTrue(engine.entered.wait(1.5))
        for level in (0.2, 0.3, 0.4, 0.5):
            audio.send(level)
        self.wait_for(lambda: self.phases(events, "warning"))
        self.assertEqual([item["index"] for item in self.phases(events, "warning")], [1])
        self.assertEqual(session.stats()["sentence_queue"], 3)
        engine.release.set()
        for level in (0.1, 0.3, 0.4, 0.5):
            self.read_sentence(session, audio, level)
        self.wait_for(lambda: session.stats()["sentences_played"] == 4)
        self.assertEqual(engine.received, [0.1, 0.3, 0.4, 0.5])
        self.assertEqual(session.stats()["sentences_dropped"], 1)
        self.assertEqual(session.stats()["dropped_frames"], 0)

    def test_failed_sentence_does_not_block_the_next_one(self):
        class FailingEngine(FakeEngine):
            def convert(self, pcm, sample_rate, reference, cancel):
                result = super().convert(pcm, sample_rate, reference, cancel)
                if len(self.received) == 1:
                    raise RuntimeError("conversion failed")
                return result

        session, audio, events, _ = self.start_session(FailingEngine())
        audio.send(0.1)
        audio.send(0.2)
        self.read_sentence(session, audio, 0.2)
        self.wait_for(lambda: session.stats()["sentences_played"] == 1)
        self.assertEqual([item["index"] for item in self.phases(events, "failed")], [0])
        self.assertEqual(session.stats()["sentences_failed"], 1)

    def test_stop_mutes_and_waits_for_inference_before_reopen(self):
        engine = BlockingEngine(0.3)
        cancelled = Event()
        session, audio, events, thread = self.start_session(engine, cancelled)
        audio.send(0.2)
        self.wait_for(lambda: session.stats()["output_queue_frames"] == 481)
        np.testing.assert_allclose(audio.read(10), 0.2)
        self.wait_for(lambda: self.phases(events, "playing"))
        audio.send(0.3)
        self.assertTrue(engine.entered.wait(1.5))
        audio.send(0.4)
        self.wait_for(lambda: session.stats()["sentence_queue"] == 1)
        cancelled.set()
        np.testing.assert_allclose(audio.read(10), 0)
        self.assertTrue(audio.playback_stream.closed.wait(1.5))
        self.assertTrue(engine.cancel.is_set())
        thread.join(2.1)
        self.assertTrue(thread.is_alive())
        self.assertEqual(session.stats()["sentence_queue"], 0)
        self.assertEqual(session.stats()["output_queue_frames"], 0)
        engine.release.set()
        thread.join(1.5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(engine.exited.is_set())
        self.assertEqual(session.stats()["sentences_played"], 0)
        cancelled.clear()
        restarted, new_audio, _, _ = self.start_session(engine, cancelled)
        np.testing.assert_allclose(new_audio.read(481), 0)
        new_audio.send(0.5)
        self.read_sentence(restarted, new_audio, 0.5)
        self.assertEqual(engine.received, [0.2, 0.3, 0.5])


if __name__ == "__main__":
    unittest.main()
