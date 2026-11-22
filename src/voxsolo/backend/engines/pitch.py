"""Map voiced pitch in semitones and track causal changes in speaking register."""

from dataclasses import dataclass
import math
from numbers import Real

import numpy as np


FRAMES_PER_SECOND = 100
RMVPE_HOP = 160
_HISTORY_FRAMES = 256


def _number(value, low, high):
    return isinstance(value, Real) and not isinstance(value, bool) and low <= value <= high


@dataclass(frozen=True)
class PitchMapping:
    """Centers use 12 * log2(Hz). A unit scale preserves the original width."""

    source_center: float
    target_center: float
    low_scale: float = 1.0
    high_scale: float = 1.0
    knee: float = 2.0

    def __post_init__(self):
        low, high = 12 * math.log2(35), 12 * math.log2(1000)
        if not all(_number(value, low, high) for value in (self.source_center, self.target_center)):
            raise ValueError("Pitch mapping centers must be inside 35–1000 Hz.")
        if not all(_number(value, 0.5, 1.5) for value in (self.low_scale, self.high_scale)):
            raise ValueError("Pitch mapping slopes must be between 0.5 and 1.5.")
        if not _number(self.knee, 0.1, 12.0):
            raise ValueError("Pitch mapping knee must be within 0.1–12 semitones.")

    def map_semitones(self, values):
        delta = np.asarray(values) - self.source_center
        scale = np.where(delta < 0, self.low_scale, self.high_scale)
        center_curve = self.knee * np.tanh(delta / self.knee)
        return self.target_center + scale * delta + (1 - scale) * center_curve


@dataclass(frozen=True)
class DriftSettings:
    """Use the calibrated source interval in semitones as the drift reference."""

    source_low: float
    source_high: float
    window_seconds: float = 10.0
    deadband: float = 0.7
    limit: float = 1.5
    slew: float = 0.3
    min_salience: float = 0.03
    min_tail_fraction: float = 0.2
    gap_seconds: float = 2.0

    def __post_init__(self):
        if (not _number(self.source_low, 12 * math.log2(35), 12 * math.log2(1000))
                or not _number(self.source_high, self.source_low, 12 * math.log2(1000))
                or self.source_low == self.source_high):
            raise ValueError("Expected an increasing source pitch interval.")
        limits = ((self.window_seconds, 0.2, 60), (self.deadband, 0.1, 4), (self.limit, 0.1, 4),
                  (self.slew, 0.01, 2), (self.min_salience, 0.03, 1),
                  (self.min_tail_fraction, 0.1, 1), (self.gap_seconds, 0.1, 30))
        if not all(_number(*bounds) for bounds in limits):
            raise ValueError("Invalid pitch drift settings.")


class PitchDrift:
    """Commit each raw observation and its correction on the 10 ms input clock."""

    def __init__(self, mapping, settings):
        if not settings.source_low <= mapping.source_center <= settings.source_high:
            raise ValueError("Calibrated center is outside the calibrated source interval.")
        self.mapping = mapping
        self.settings = settings
        self.window_frames = round(settings.window_seconds * FRAMES_PER_SECOND)
        self.gap_frames = round(settings.gap_seconds * FRAMES_PER_SECOND)
        self.observations = np.empty(self.window_frames)
        self.history = np.zeros(_HISTORY_FRAMES)
        self.reset()

    def reset(self):
        self.last_frame = -1
        self.last_voiced = None
        self.offset = self.goal = 0.0
        self.used = self.direction = self.voiced_frames = self.windows = 0
        self.last_median_delta = self.last_tail_fraction = 0.0
        self.budget_limited = False
        self.history.fill(0.0)

    def corrections(self, raw_f0, salience, first_frame):
        if len(raw_f0) > len(self.history):
            raise ValueError("RMVPE window exceeds the pitch drift history.")
        # RVC consumes [3:-1] from centered RMVPE output. The last frame
        # estimates the right edge and the first three stabilize the window.
        end_frame = first_frame + len(raw_f0) - 1
        for frame in range(max(0, self.last_frame + 1, first_frame + 3), end_frame):
            index = frame - first_frame
            self._observe(frame, float(raw_f0[index]), float(salience[index]))
            self.history[frame % len(self.history)] = self.offset
            self.last_frame = frame
        frames = np.arange(first_frame, first_frame + len(raw_f0))
        valid = (frames >= max(0, self.last_frame + 1 - len(self.history))) & (frames <= self.last_frame)
        correction = np.zeros(len(frames))
        correction[valid] = self.history[frames[valid] % len(self.history)]
        return correction

    def _observe(self, frame, frequency, salience):
        if self.last_voiced is not None and frame - self.last_voiced > self.gap_frames:
            self.used = self.direction = 0
            self.goal = 0.0 if self.budget_limited else self.offset
            self.last_voiced = None
        if not 35 <= frequency <= 1000 or not self.settings.min_salience <= salience <= 1:
            return
        self.last_voiced = frame
        self.voiced_frames += 1
        if not self.budget_limited:
            self.observations[self.used] = 12 * math.log2(frequency)
            self.used += 1
            if self.used == self.window_frames:
                self._update_goal()
        step = self.settings.slew / FRAMES_PER_SECOND
        self.offset += max(-step, min(step, self.goal - self.offset))

    def _update_goal(self):
        self.used = 0
        self.windows += 1
        settings = self.settings
        median = float(np.median(self.observations))
        delta = median - self.mapping.source_center
        self.last_median_delta = delta
        if delta >= 0:
            tail = np.count_nonzero(self.observations > settings.source_high) / self.window_frames
        else:
            tail = np.count_nonzero(self.observations < settings.source_low) / self.window_frames
        self.last_tail_fraction = tail
        direction = 0
        if abs(delta) > settings.deadband and tail >= settings.min_tail_fraction:
            direction = 1 if delta > 0 else -1
        if direction == self.direction:
            if direction:
                offset = self.mapping.target_center - float(self.mapping.map_semitones(median))
                self.goal = max(-settings.limit, min(settings.limit, offset))
            else:
                self.goal = 0.0
        self.direction = direction

    def retreat(self):
        """Slew back to the calibrated map when a session exceeds its budget."""
        self.budget_limited = True
        self.used = self.direction = 0
        self.goal = 0.0

    def diagnostics(self):
        return {
            "offset_st": round(self.offset, 4), "target_offset_st": round(self.goal, 4),
            "voiced_frames": self.voiced_frames, "windows": self.windows,
            "last_median_delta_st": round(self.last_median_delta, 3),
            "last_tail_fraction": round(self.last_tail_fraction, 3),
            "budget_limited": self.budget_limited,
        }


def rmvpe_pitch_with_salience(model, audio, threshold=0.03):
    """Use the pinned RMVPE CUDA path and retain its existing peak salience."""
    mel = model.extract_mel(audio, center=True)
    hidden = model.mel2hidden(mel).squeeze(0).cpu().numpy()
    if model.is_half:
        hidden = hidden.astype(np.float32)
    return model.decode(hidden, thred=threshold), hidden.max(axis=1)


def map_rmvpe_pitch(raw_f0, mapping, formant_compensation, correction=None):
    """Retain RVC's Hz-domain interpolation of gaps between voiced frames."""
    f0 = raw_f0.copy()
    voiced = f0 > 0
    if not voiced.any():
        return f0
    if correction is None and mapping.low_scale == mapping.high_scale == 1.0:
        # Match the pinned integer transposition path, including rounding.
        f0[~voiced] = np.interp(np.flatnonzero(~voiced), np.flatnonzero(voiced), f0[voiced])
        f0 *= 2 ** ((mapping.target_center - mapping.source_center + formant_compensation) / 12)
        return f0
    semitones = 12 * np.log2(f0[voiced].astype(np.float64))
    mapped = mapping.map_semitones(semitones) + formant_compensation
    if correction is not None:
        mapped += correction[voiced]
    f0[voiced] = np.exp2(mapped / 12)
    f0[~voiced] = np.interp(np.flatnonzero(~voiced), np.flatnonzero(voiced), f0[voiced])
    return f0
