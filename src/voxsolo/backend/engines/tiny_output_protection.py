"""Protect Tiny's output using the corresponding source audio as a guide."""

from collections import deque
from math import log10, sqrt

import numpy as np
from scipy.ndimage import maximum_filter1d


_FRAME_MS = 10
_PRE_ROLL_MS = 120
_HOLD_MS = 80
_LOOKAHEAD_MS = 5
_RELEASE_MS = 80
_PEAK = 0.95
_SILENCE_DB = -240.0


def _rms_db(samples):
    power = np.mean(np.square(samples, dtype=np.float64))
    return 20 * log10(max(sqrt(power), 1e-12))


class TinyOutputProtection:
    """Keep capture and synthesis clocks running through pauses and peaks."""

    def __init__(self, sample_rate=48000, *, pre_roll_ms=_PRE_ROLL_MS):
        if type(pre_roll_ms) is not int or pre_roll_ms < 2 * _FRAME_MS or pre_roll_ms % _FRAME_MS:
            raise ValueError("Tiny output protection requires at least two whole analysis frames")
        self._frames = round(sample_rate * _FRAME_MS / 1000)
        self._pre_roll = pre_roll_ms // _FRAME_MS
        self._hold = _HOLD_MS // _FRAME_MS
        self._lookahead = round(sample_rate * _LOOKAHEAD_MS / 1000)
        if not 0 < self._lookahead < self._frames:
            raise ValueError("Invalid Tiny output protection sample rate")
        self.delay_frames = self._frames * (self._pre_roll + 1) + self._lookahead
        self._ramp = np.arange(1, self._frames + 1, dtype=np.float64) / self._frames
        release_frames = sample_rate * _RELEASE_MS / 1000
        self._release_curve = np.exp(-np.arange(1, self._frames + 1) / release_frames)
        self.reset()

    def reset(self):
        silence = np.zeros(self._frames, dtype=np.float32)
        self._pending = deque([(silence, _SILENCE_DB, False, False)] * self._pre_roll)
        self._previous_levels = deque([_SILENCE_DB] * 2, maxlen=2)
        self._noise_levels = deque(maxlen=300)
        self._frames_until_noise_update = 0
        self._threshold_db = -58.0
        self._remaining_hold = 0
        self._gate_gain = 0.0
        self._weak_reduction_db = 0.0
        self._source_partial = np.empty(0, dtype=np.float32)
        self._output_partial = np.empty(0, dtype=np.float32)
        # Reserve one analysis frame so smaller calls have a fixed sample delay.
        self._ready = silence
        self._previous_gate_target = None
        self._peak_tail = np.zeros(self._lookahead, dtype=np.float32)
        self._attack_history = np.zeros(self._lookahead, dtype=np.float64)
        self._release_db = 0.0

    def process(self, source_aligned, output):
        """Return the same number of float32 samples as each aligned input."""
        if source_aligned.ndim != 1 or output.ndim != 1 or source_aligned.shape != output.shape:
            raise ValueError("Tiny output protection requires matching mono audio")
        source = np.concatenate((self._source_partial, source_aligned))
        signal = np.concatenate((self._output_partial, output))
        frames = len(signal) // self._frames
        ready = [self._ready]
        for first in range(0, frames * self._frames, self._frames):
            last = first + self._frames
            gated = self._gate_frame(source[first:last], signal[first:last])
            ready.append(self._limit_frame(gated))
        self._source_partial = source[frames * self._frames:].copy()
        self._output_partial = signal[frames * self._frames:].copy()
        combined = np.concatenate(ready)
        self._ready = combined[len(output):].copy()
        return combined[:len(output)].astype(np.float32, copy=False)

    def _gate_frame(self, source, output):
        level_db = _rms_db(source)
        self._noise_levels.append(level_db)
        if self._frames_until_noise_update == 0:
            self._threshold_db = float(np.clip(np.percentile(self._noise_levels, 20) + 10, -58, -48))
            self._frames_until_noise_update = 10
        self._frames_until_noise_update -= 1
        active = level_db >= self._threshold_db
        held = active or self._remaining_hold > 0
        self._remaining_hold = self._hold if active else max(0, self._remaining_hold - 1)
        self._pending.append((output, level_db, active, held))
        wave, level_db, _, held = self._pending.popleft()

        pre_roll_bounds = sum(frame[2] for frame in self._pending)
        gate_target = float(held or pre_roll_bounds)
        if self._previous_gate_target is None:
            self._previous_gate_target = gate_target
        # The true next gate target can only be higher than this estimate:
        # its window also contains one source frame not received yet.
        next_gate_minimum = float(self._pending[0][3] or pre_roll_bounds - self._pending[0][2])
        gate_end = (self._previous_gate_target + gate_target + next_gate_minimum) / 3
        gain = self._gate_gain + (gate_end - self._gate_gain) * self._ramp
        self._gate_gain = gate_end
        self._previous_gate_target = gate_target

        # Two adjacent source frames on each side protect brief consonants.
        reference_db = max(*self._previous_levels, level_db, self._pending[0][1], self._pending[1][1])
        self._previous_levels.append(level_db)
        protect_weight = float(np.clip((-31 - reference_db) / 7, 0, 1))
        excess_db = max(0.0, _rms_db(wave) - reference_db - 18)
        weak_reduction_db = min(28.0, excess_db * protect_weight)
        reduction = self._weak_reduction_db + (weak_reduction_db - self._weak_reduction_db) * self._ramp
        self._weak_reduction_db = weak_reduction_db
        return (wave * gain * np.power(10, -reduction / 20)).astype(np.float32)

    def _limit_frame(self, output):
        signal = np.concatenate((self._peak_tail, output))
        self._peak_tail = signal[self._frames:]
        window = self._lookahead + 1
        peaks = maximum_filter1d(np.abs(signal), size=window, origin=-(window // 2))[:self._frames]
        required_db = 20 * np.log10(np.maximum(peaks.astype(np.float64) / _PEAK, 1))

        # The causal average of future peaks reaches full attenuation on time.
        history = np.concatenate((self._attack_history, required_db))
        running = np.cumsum(np.concatenate(([0.0], history)))
        attack_db = (running[window:] - running[:-window]) / window
        self._attack_history = history[self._frames:]
        release = self._release_curve
        reduction = np.maximum.accumulate(np.maximum(attack_db / release, self._release_db)) * release
        self._release_db = reduction[-1]
        limited = signal[:self._frames] * np.power(10, -reduction / 20)
        return limited.astype(np.float32)
