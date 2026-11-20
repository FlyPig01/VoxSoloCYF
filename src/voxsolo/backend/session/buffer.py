"""Fixed-capacity, thread-safe PCM queue for variable callback sizes."""

from threading import Lock

import numpy as np


class PcmBuffer:
    def __init__(self, capacity):
        self.samples = np.zeros(capacity, dtype=np.float32)
        self.capacity = capacity
        self.read_at = 0
        self.size = 0
        self.peak = 0
        self.dropped = 0
        self.lock = Lock()

    @property
    def available(self):
        with self.lock:
            return self.size

    def write(self, data):
        with self.lock:
            if len(data) > self.capacity:
                self.dropped += len(data) - self.capacity
                data = data[-self.capacity:]
            overflow = max(0, self.size + len(data) - self.capacity)
            self.read_at = (self.read_at + overflow) % self.capacity
            self.size -= overflow
            self.dropped += overflow
            write_at = (self.read_at + self.size) % self.capacity
            first = min(len(data), self.capacity - write_at)
            self.samples[write_at:write_at + first] = data[:first]
            self.samples[:len(data) - first] = data[first:]
            self.size += len(data)
            self.peak = max(self.peak, self.size)

    def read_into(self, target, *, exact=False):
        with self.lock:
            if exact and self.size < len(target):
                return 0
            count = min(self.size, len(target))
            first = min(count, self.capacity - self.read_at)
            target[:first] = self.samples[self.read_at:self.read_at + first]
            target[first:count] = self.samples[:count - first]
            self.read_at = (self.read_at + count) % self.capacity
            self.size -= count
            return count
