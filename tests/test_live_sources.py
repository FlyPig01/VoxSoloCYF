"""Check output isolation across in-place mode changes and worker failures."""

from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from voxsolo.backend.session.live import CONVERTED, RAW, LiveSession


class FakeAudio:
    def __init__(self):
        self.opened = []
        self.closed = []
        self.consumers = {}
        self.capture_stream = SimpleNamespace(active=True)

    @contextmanager
    def capture(self, device, consume):
        self.capture_callback = consume
        self.opened.append(device)
        try:
            yield self.capture_stream
        finally:
            self.closed.append(device)

    @contextmanager
    def playback(self, device, produce):
        self.consumers[device] = produce
        self.opened.append(device)
        try:
            yield SimpleNamespace(active=True)
        finally:
            self.closed.append(device)

    def drain(self, device, frames=480):
        output = np.full(frames, np.nan, dtype=np.float32)
        self.consumers[device](output, False)
        return output


class LiveSourceTests(unittest.TestCase):
    def setUp(self):
        self.audio = FakeAudio()
        self.cancelled = Event()
        self.ready = Event()
        self.blocker = Event()
        self.events = []
        self.errors = []
        self.thread = None
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.cancelled.set()
        self.blocker.set()
        if self.thread:
            self.thread.join(2)
            self.assertFalse(self.thread.is_alive())

    def start(self, engine=None, *, source=RAW, prepare_engine=None, release_engine=None):
        self.session = LiveSession(
            self.audio, engine, 160, self.cancelled, lambda kind, data: self.events.append((kind, data)),
            source=source, prepare_engine=prepare_engine, release_engine=release_engine,
        )

        def run():
            try:
                self.session.run(1, 2, 3, self.ready.set)
            except RuntimeError as error:
                self.errors.append(str(error))

        self.thread = Thread(target=run, daemon=True)
        self.thread.start()
        self.assertTrue(self.ready.wait(2))

    def send(self, value, samples=480):
        self.audio.capture_callback(np.full(samples, value, dtype=np.float32), False)

    def await_output(self, source, input_value, expected):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            self.send(input_value)
            sleep(0.005)
            output = self.audio.drain(2)
            self.audio.drain(3)
            self.assertTrue(np.isin(output, (np.float32(0), np.float32(expected))).all(), output)
            if output.any() and ("route", {"source": source, "phase": "active"}) in self.events:
                return
        self.fail(f"No {source} output reached the virtual microphone")

    def assert_muted(self):
        self.assertFalse(self.audio.drain(2).any())
        self.assertFalse(self.audio.drain(3).any())

    def test_raw_converted_raw_keeps_ports_and_drops_old_generations(self):
        warming = Event()
        converting = Event()
        inference_done = Event()
        self.addCleanup(inference_done.set)

        def convert(block):
            if converting.is_set():
                inference_done.wait(2)
            return -block

        engine = Mock()
        engine.process.side_effect = convert
        engine.memory_stats.return_value = {"allocated_bytes": 512}

        def prepare():
            warming.set()
            self.blocker.wait(2)
            return engine

        release = Mock()
        self.start(prepare_engine=prepare, release_engine=release)
        self.await_output(RAW, 0.15, 0.15)
        self.assertFalse(warming.is_set())
        self.session.switch_source(CONVERTED)
        self.assertTrue(warming.wait(2))
        self.send(0.85, 7680)
        self.assert_muted()
        self.blocker.set()
        self.await_output(CONVERTED, 0.3, -0.3)
        converting.set()
        self.send(0.45, 7680)
        self.session.switch_source(RAW)
        self.assert_muted()
        inference_done.set()
        self.await_output(RAW, 0.55, 0.55)
        self.assertIsNone(self.session.engine)
        self.assertEqual(release.call_count, 2)
        self.assertEqual(self.audio.opened, [1, 2, 3])
        self.assertEqual(self.audio.closed, [])
        self.assertEqual(self.errors, [])

    def test_failed_conversion_and_unplug_close_streams_muted(self):
        def fail_engine():
            raise RuntimeError("test conversion failure")

        self.start(prepare_engine=fail_engine)
        self.await_output(RAW, 0.15, 0.15)
        self.session.switch_source(CONVERTED)
        self.thread.join(3)
        self.assertEqual(self.errors, ["test conversion failure"])
        self.assertEqual(self.audio.closed, [3, 2, 1])
        self.assert_muted()

    def test_disconnected_input_closes_all_streams(self):
        self.start()
        self.await_output(RAW, 0.15, 0.15)
        self.audio.capture_stream.active = False
        self.thread.join(3)
        self.assertEqual(self.errors, ["音频设备已断开，请重新选择设备"])
        self.assertEqual(self.audio.closed, [3, 2, 1])
        self.assert_muted()
