"""Check that the live output is muted when rendering fails or input disappears."""

from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from voxsolo.backend.session.live import LiveSession


class FakeAudio:
    def __init__(self):
        self.capture_stream = SimpleNamespace(active=True)
        self.closed = []
        self.closing_samples = []

    @contextmanager
    def capture(self, device, consume):
        self.push = consume
        try:
            yield self.capture_stream
        finally:
            self.closed.append(device)

    @contextmanager
    def playback(self, device, produce):
        try:
            yield SimpleNamespace(active=True)
        finally:
            samples = np.full(480, np.nan, dtype=np.float32)
            produce(samples, False)
            self.closing_samples.append(samples)
            self.closed.append(device)


class LiveSessionTests(TestCase):
    def setUp(self):
        self.audio = FakeAudio()
        self.engine = Mock()
        self.engine.memory_stats.return_value = {}
        self.session = LiveSession(self.audio, self.engine, 160, Event(), Mock())

    def test_gpu_session_requests_cpu_fallback_for_backlog_or_dropped_input(self):
        gpu_engine = SimpleNamespace(fallback_on_block_overrun=True, process=Mock())
        session = LiveSession(self.audio, gpu_engine, 320, Event(), Mock())

        self.assertFalse(session._gpu_backlog_requires_fallback(600))
        session.input.write(np.zeros(session.frames * 2, dtype=np.float32))
        self.assertFalse(session._gpu_backlog_requires_fallback(400))
        self.assertTrue(session._gpu_backlog_requires_fallback(401))
        session.input.write(np.zeros(session.frames * 2, dtype=np.float32))
        self.assertTrue(session._gpu_backlog_requires_fallback(330))

        cpu_session = LiveSession(self.audio, SimpleNamespace(process=Mock()), 120, Event(), Mock())
        cpu_session.input.write(np.zeros(cpu_session.frames * 4, dtype=np.float32))
        self.assertFalse(cpu_session._gpu_backlog_requires_fallback(1_000))

    def test_conversion_failure_mutes_pending_output_before_releasing_devices(self):
        def ready():
            self.audio.push(np.full(self.session.frames * 3, 0.2, dtype=np.float32), False)

        pcm = np.full(self.session.frames, 0.3, dtype=np.float32)
        self.engine.process.side_effect = [pcm, pcm, RuntimeError("test conversion failure")]
        with self.assertRaisesRegex(RuntimeError, "test conversion failure"):
            self.session.run(1, 2, 3, ready)
        self.assertEqual(self.audio.closed, [3, 2, 1])
        self.assertTrue(all(np.count_nonzero(samples) == 0 for samples in self.audio.closing_samples))

    def test_device_disconnect_mutes_and_releases_all_streams(self):
        def ready():
            self.audio.capture_stream.active = False

        with self.assertRaisesRegex(RuntimeError, "音频设备已断开"):
            self.session.run(1, 2, 3, ready)
        self.assertEqual(self.audio.closed, [3, 2, 1])
        self.assertTrue(all(np.count_nonzero(samples) == 0 for samples in self.audio.closing_samples))

    def test_pitch_drift_retreats_only_after_sustained_budget_breaches(self):
        self.engine.pitch_drift_active = True
        self.engine.limit_pitch_drift.side_effect = lambda: setattr(self.engine, "pitch_drift_active", False)
        self.engine.pitch_diagnostics.return_value = {"drift": {"budget_limited": True}}
        for elapsed in [200] + [40] * 12:
            self.session._check_pitch_budget(elapsed)
        self.engine.limit_pitch_drift.assert_not_called()

        for elapsed in [180] * 8:
            self.session._check_pitch_budget(elapsed)
        self.engine.limit_pitch_drift.assert_called_once_with()
        self.assertTrue(self.session.stats()["pitch_control"]["drift"]["budget_limited"])
