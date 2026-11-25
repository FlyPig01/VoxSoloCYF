"""Attenuate spurious voiced energy during source fricatives in CPU real time."""

import numpy as np
from scipy.fft import rfft, rfftfreq
from scipy.ndimage import maximum_filter1d
from scipy.signal import butter, resample_poly, sosfiltfilt
from scipy.signal.windows import hann


_RATE = 48_000
_ANALYSIS_RATE = 16_000
_HOP = _RATE // 100
_ANALYSIS_HOP = _ANALYSIS_RATE // 100
_WINDOW_SIZE = 640
_FFT_SIZE = 1_024
_WINDOW = hann(_WINDOW_SIZE, sym=False).astype(np.float32)
_FREQUENCIES = rfftfreq(_FFT_SIZE, 1 / _ANALYSIS_RATE)
_HIGH = (_FREQUENCIES >= 2_600) & (_FREQUENCIES <= 7_400)
_LOW = (_FREQUENCIES >= 100) & (_FREQUENCIES <= 1_900)
_LOW_PASS = butter(4, 1_950, fs=_RATE, output="sos")
_TAPER = np.array([0.20, 0.55, 1.0, 0.55, 0.20])
_MAX_LOW_BAND_ATTENUATION = 1 - 10 ** (-20 / 20)


def _features(samples: np.ndarray, frame_count: int):
    pcm = resample_poly(samples, 1, 3).astype(np.float32)
    half_window = _WINDOW_SIZE // 2
    padded = np.pad(pcm, (half_window, half_window + 12 * _ANALYSIS_HOP))
    frames = np.lib.stride_tricks.sliding_window_view(padded, _WINDOW_SIZE)[::_ANALYSIS_HOP][:frame_count]
    energy = np.abs(rfft(frames * _WINDOW, n=_FFT_SIZE, axis=-1)) ** 2
    total_energy = np.maximum(np.sum(energy, axis=-1), 1e-10)
    high_share = np.sum(energy[:, _HIGH], axis=-1) / total_energy
    low_share = np.sum(energy[:, _LOW], axis=-1) / total_energy
    rms = np.sqrt(np.mean(frames ** 2, axis=-1))
    periodicity = np.empty(len(frames), dtype=np.float32)
    for index, frame in enumerate(frames):
        centered = frame - frame.mean()
        correlation = np.correlate(centered, centered, mode="full")[len(frame) - 1:]
        # Test lags corresponding to 60–333 Hz at the analysis rate.
        periodicity[index] = np.max(correlation[48:267]) / max(correlation[0], 1e-10)
    return high_share, low_share, rms, periodicity


def _suppression_ramp(source: np.ndarray, generated: np.ndarray, frame_count: int) -> np.ndarray:
    source_high, source_low, source_rms, source_periodicity = _features(source, frame_count)
    output_high, output_low, output_rms, output_periodicity = _features(generated, frame_count)
    nearby_speech = maximum_filter1d(np.where(source_low > 0.65, source_rms, 0), size=21, mode="constant")
    confidence = (
        np.clip((source_high - 0.60) / 0.22, 0, 1)
        * np.clip((0.28 - source_low) / 0.12, 0, 1)
        * np.clip((0.42 - source_periodicity) / 0.14, 0, 1)
        * np.clip((source_rms - 0.0025) / 0.006, 0, 1)
        * np.clip((nearby_speech - 0.008) / 0.011, 0, 1)
        * np.clip((output_low - 0.35) / 0.38, 0, 1)
        * np.clip((output_periodicity - 0.37) / 0.27, 0, 1)
        * np.clip((output_rms - 0.0015) / 0.004, 0, 1)
        * np.clip((source_high - output_high - 0.18) / 0.4, 0, 1)
    )
    # Taper around a confirmed artifact and stop the ramp where the source contains a vowel.
    ramp = np.convolve(confidence, _TAPER, mode="same")
    return np.clip(ramp, 0, 1) * np.clip((0.47 - source_low) / 0.15, 0, 1)


class PeriodicNoiseSuppressor:
    """Pair samples on the source timeline with 120 ms of bounded output lookahead."""

    _CONTEXT = _RATE * 120 // 1_000

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._source = np.empty(0, dtype=np.float32)
        self._generated = np.empty(0, dtype=np.float32)
        self._emitted = 0

    def process(self, source: np.ndarray, generated: np.ndarray) -> np.ndarray:
        self._source = np.concatenate((self._source, source))
        self._generated = np.concatenate((self._generated, generated))
        available = min(len(self._source), len(self._generated))
        finish = available - self._CONTEXT
        if finish <= self._emitted:
            return np.empty(0, dtype=np.float32)

        interval = slice(self._emitted, finish)
        target = self._generated[:available]
        frame_count = available // _HOP
        confidence = _suppression_ramp(self._source[:available], target, frame_count)
        strength = np.interp(np.arange(self._emitted, finish), np.arange(frame_count) * _HOP, confidence)
        result = target[interval]
        if np.any(strength):
            low = sosfiltfilt(_LOW_PASS, target)[interval]
            result = result - strength * _MAX_LOW_BAND_ATTENUATION * low

        remove = max(0, finish - self._CONTEXT)
        self._source = self._source[remove:]
        self._generated = self._generated[remove:]
        self._emitted = finish - remove
        return np.ascontiguousarray(result, dtype=np.float32)
