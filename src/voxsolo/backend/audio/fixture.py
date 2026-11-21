"""Deterministic speech source paced at audio speed for acceptance checks."""

from contextlib import contextmanager
from threading import Event, Thread
from time import perf_counter

import numpy as np
from scipy.signal import resample_poly
import soundfile as sf

from .wasapi import RATE


class FixtureAudio:
    def __init__(self, physical, path):
        self.physical = physical
        samples, rate = sf.read(path, dtype="float32", always_2d=True)
        if not len(samples):
            raise ValueError("Empty audio fixture")
        mono = samples.mean(axis=1)
        self.samples = resample_poly(mono, RATE, rate).astype(np.float32, copy=False)
        self.active = False

    def devices(self):
        return self.physical.devices()

    def playback(self, device, produce):
        return self.physical.playback(device, produce)

    def test_virtual_microphone(self, cancelled):
        return self.physical.test_virtual_microphone(cancelled)

    @contextmanager
    def capture(self, device, consume):
        stop = Event()
        frames = RATE // 100
        indices = np.arange(frames)

        def feed():
            offset = 0
            deadline = perf_counter()
            try:
                while not stop.is_set():
                    consume(self.samples[(indices + offset) % len(self.samples)], False)
                    offset += frames
                    deadline += frames / RATE
                    stop.wait(max(0, deadline - perf_counter()))
            finally:
                self.active = False

        self.active = True
        thread = Thread(target=feed, name="voxsolo-test-input", daemon=True)
        thread.start()
        try:
            yield self
        finally:
            stop.set()
            thread.join()
