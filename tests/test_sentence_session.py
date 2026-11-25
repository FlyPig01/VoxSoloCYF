import unittest
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

import numpy as np

from voxsolo.backend.session.sentence import QUEUE_DEPTH, SentenceSegmenter, SentenceSession


class SentenceSegmenterTests(unittest.TestCase):
    def setUp(self):
        self.segmenter = SentenceSegmenter(48000, 20)
        self.frame = 960

    def tone(self, level=0.2):
        return np.full(self.frame, level, dtype=np.float32)

    def silence(self):
        return np.zeros(self.frame, dtype=np.float32)

    def finish_after_silence(self):
        for _ in range(39):
            self.assertEqual(self.segmenter.push(self.silence()), [])
        return self.segmenter.push(self.silence())

    def test_speech_then_silence_makes_one_sentence(self):
        for _ in range(3):
            self.assertEqual(self.segmenter.push(self.silence()), [])
        for _ in range(20):
            self.assertEqual(self.segmenter.push(self.tone()), [])
        sentences = self.finish_after_silence()
        self.assertEqual(len(sentences), 1)
        sentence = sentences[0]
        self.assertEqual(sentence.index, 0)
        self.assertEqual(sentence.duration_ms, 620)
        self.assertEqual(sentence.trailing_silence_ms, 800)
        np.testing.assert_array_equal(sentence.samples, np.concatenate((
            np.tile(self.silence(), 3), np.tile(self.tone(), 20), np.tile(self.silence(), 8),
        )))

    def test_shorter_pauses_preserve_both_phrases_in_one_sentence(self):
        for pause_frames in (18, 25, 32):
            with self.subTest(pause_ms=pause_frames * 20):
                self.segmenter = SentenceSegmenter(48000, 20)
                for _ in range(20):
                    self.assertEqual(self.segmenter.push(self.tone()), [])
                for _ in range(pause_frames):
                    self.assertEqual(self.segmenter.push(self.silence()), [])
                for _ in range(20):
                    self.assertEqual(self.segmenter.push(self.tone(0.3)), [])
                sentences = self.finish_after_silence()
                self.assertEqual(len(sentences), 1)
                np.testing.assert_array_equal(sentences[0].samples, np.concatenate((
                    np.tile(self.tone(), 20), np.tile(self.silence(), pause_frames),
                    np.tile(self.tone(0.3), 20), np.tile(self.silence(), 8),
                )))

    def test_weak_speech_after_initial_quiet_frames_is_retained(self):
        for _ in range(20):
            self.assertEqual(self.segmenter.push(self.tone()), [])
        for _ in range(12):
            self.assertEqual(self.segmenter.push(self.silence()), [])
        for _ in range(7):
            self.assertEqual(self.segmenter.push(self.tone(0.004)), [])
        for _ in range(20):
            self.assertEqual(self.segmenter.push(self.silence()), [])
        sentences = self.segmenter.push(self.silence())
        self.assertEqual(len(sentences), 1)
        self.assertEqual(sentences[0].trailing_silence_ms, 800)
        np.testing.assert_array_equal(sentences[0].samples, np.concatenate((
            np.tile(self.tone(), 20), np.tile(self.silence(), 12),
            np.tile(self.tone(0.004), 7), np.tile(self.silence(), 8),
        )))

    def test_too_short_speech_is_discarded(self):
        for _ in range(5):
            self.segmenter.push(self.tone())
        self.assertEqual(self.finish_after_silence(), [])
        self.assertEqual(self.segmenter.index, 0)
        self.assertFalse(self.segmenter.speaking)

    def test_long_speech_is_cut_at_maximum(self):
        produced = []
        for _ in range(700):
            produced.extend(self.segmenter.push(self.tone()))
        self.assertGreaterEqual(len(produced), 1)
        self.assertGreaterEqual(produced[0].duration_ms, 11900)
        self.assertLessEqual(produced[0].duration_ms, 12100)

    def test_short_continuation_after_maximum_is_retained(self):
        for _ in range(599):
            self.assertEqual(self.segmenter.push(self.tone()), [])
        first = self.segmenter.push(self.tone())
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].duration_ms, 12000)
        for _ in range(8):
            self.assertEqual(self.segmenter.push(self.tone(0.009)), [])
        tail = self.finish_after_silence()
        self.assertEqual(len(tail), 1)
        self.assertEqual(tail[0].index, first[0].index + 1)
        np.testing.assert_array_equal(tail[0].samples, np.concatenate((
            np.tile(self.tone(0.009), 8), np.tile(self.silence(), 8),
        )))
        for _ in range(8):
            self.assertEqual(self.segmenter.push(self.tone()), [])
        self.assertEqual(self.finish_after_silence(), [])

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
        for level, frames in ((level, 20), (0.0, 42)):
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

    def send_waiting_sentences(self, session, audio, count):
        levels = [round(0.2 + index * 0.03, 2) for index in range(count)]
        for level in levels:
            audio.send(level)
            self.wait_for(lambda: session.input.available == 0)
        return levels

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
        self.assertGreaterEqual(playing["segmentation_ms"], 800)
        self.assertEqual(session.stats()["inference_steps"], 30)
        np.testing.assert_allclose(audio.read(4), [0.2, 0, 0, 0])
        self.wait_for(lambda: len(self.phases(events, "waiting")) == 2)
        self.assertEqual(session.stats()["sentences_played"], 1)

    def test_overflow_discards_oldest_waiting_and_keeps_output_in_order(self):
        engine = BlockingEngine(0.1)
        session, audio, events, _ = self.start_session(engine)
        audio.send(0.1)
        self.assertTrue(engine.entered.wait(1.5))
        levels = self.send_waiting_sentences(session, audio, QUEUE_DEPTH + 1)
        self.wait_for(lambda: self.phases(events, "warning"))
        self.assertEqual([item["index"] for item in self.phases(events, "warning")], [1])
        self.assertEqual(session.stats()["sentence_queue"], QUEUE_DEPTH)
        engine.release.set()
        expected = [0.1, *levels[1:]]
        for level in expected:
            self.read_sentence(session, audio, level)
        self.wait_for(lambda: session.stats()["sentences_played"] == len(expected))
        self.assertEqual(engine.received, expected)
        stats = session.stats()
        self.assertEqual(stats["sentence_queue_max"], QUEUE_DEPTH)
        self.assertEqual(stats["sentences_dropped"], 1)
        self.assertEqual(stats["dropped_frames"], 0)

    def test_backlog_below_limit_keeps_every_sentence_in_order(self):
        engine = BlockingEngine(0.1)
        session, audio, events, _ = self.start_session(engine)
        audio.send(0.1)
        self.assertTrue(engine.entered.wait(1.5))
        levels = self.send_waiting_sentences(session, audio, QUEUE_DEPTH - 1)
        self.wait_for(lambda: session.stats()["sentence_queue"] == len(levels))
        engine.release.set()
        expected = [0.1, *levels]
        for level in expected:
            self.read_sentence(session, audio, level)
        self.wait_for(lambda: session.stats()["sentences_played"] == len(expected))
        self.assertEqual(engine.received, expected)
        self.assertEqual(self.phases(events, "warning"), [])
        stats = session.stats()
        self.assertEqual(stats["sentence_queue_max"], len(levels))
        self.assertEqual(stats["sentences_dropped"], 0)
        self.assertEqual(stats["dropped_frames"], 0)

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
