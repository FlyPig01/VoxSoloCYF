"""Bounded outbound control and latest-value telemetry, off the audio thread."""

from collections import deque
import logging
from threading import Condition, Thread
from time import monotonic

from voxsolo.shared.protocol import send_message

log = logging.getLogger("voxsolo.worker.control")


class Outbox:
    def __init__(self, connection, disconnected, *, capacity=128):
        self.connection = connection
        self.disconnected = disconnected
        self.capacity = capacity
        self.controls = deque()
        self.telemetry = {}
        self.condition = Condition()
        self.stopping = False
        self.failed = False
        self.sending_since = None
        self.sent = 0
        self.coalesced = 0
        self.next_levels = 0.0
        self.thread = Thread(target=self._run, name="voxsolo-ipc-send", daemon=True)

    def start(self):
        self.thread.start()

    def put(self, message, *, reliable=False):
        overflow = False
        with self.condition:
            if self.stopping or self.failed:
                return False
            event = message.get("event")
            if not reliable and event in ("levels", "stats"):
                self.coalesced += int(event in self.telemetry)
                self.telemetry[event] = message
            elif len(self.controls) < self.capacity:
                self.controls.append(message)
            else:
                self.failed = True
                overflow = True
            self.condition.notify()
        if overflow:
            log.error("Control outbox reached its bounded capacity")
            self.disconnected()
        return not overflow

    def blocked(self, seconds=5):
        started = self.sending_since
        return started is not None and monotonic() - started > seconds

    def _run(self):
        try:
            while True:
                with self.condition:
                    while True:
                        if self.controls:
                            message = self.controls.popleft()
                            break
                        if self.stopping or self.failed:
                            return
                        if "stats" in self.telemetry:
                            message = self.telemetry.pop("stats")
                            break
                        now = monotonic()
                        if "levels" in self.telemetry and now >= self.next_levels:
                            message = self.telemetry.pop("levels")
                            self.next_levels = now + 0.1
                            break
                        self.condition.wait(0.1)
                self.sending_since = monotonic()
                send_message(self.connection, message)
                self.sending_since = None
                self.sent += 1
        except (OSError, EOFError, ValueError):
            self.failed = True
            self.disconnected()
        finally:
            self.sending_since = None

    def close(self, timeout=0.7):
        with self.condition:
            self.stopping = True
            self.telemetry.clear()
            self.condition.notify_all()
        self.thread.join(timeout=timeout)
