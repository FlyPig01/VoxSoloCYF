"""Restore weakened unvoiced fricatives in MeanVC 2's generated mel spectrogram."""

from functools import lru_cache

import numpy as np
from scipy.fft import rfft, rfftfreq
from scipy.signal.windows import hann


SAMPLE_RATE = 16_000
HOP = 160
_WINDOW_SIZE = 640
_FFT_SIZE = 1_024
_CONTEXT_FRAMES = 6
SOURCE_CONTEXT = _CONTEXT_FRAMES * HOP + _WINDOW_SIZE // 2
_WINDOW = hann(_WINDOW_SIZE, sym=False).astype(np.float32)
_FREQUENCIES = rfftfreq(_FFT_SIZE, d=1 / SAMPLE_RATE)
_HIGH_BAND = (_FREQUENCIES >= 2_600) & (_FREQUENCIES <= 7_400)
_LOW_BAND = (_FREQUENCIES >= 100) & (_FREQUENCIES <= 1_900)
_EPSILON = 1e-10


@lru_cache(maxsize=1)
def warmup_fricative_repair():
    from librosa import filters, mel_frequencies

    basis = filters.mel(sr=SAMPLE_RATE, n_fft=_FFT_SIZE, n_mels=80, fmin=0, fmax=SAMPLE_RATE / 2)
    centers = mel_frequencies(n_mels=82, fmin=0, fmax=SAMPLE_RATE / 2)[1:-1]
    low = np.clip((2_200 - centers) / 900, 0, 1).astype(np.float32)
    high = np.clip((centers - 2_600) / 1_200, 0, 1).astype(np.float32)
    return basis, low, high


def _source_windows(source, first_frame, frame_count, source_offset):
    first = first_frame * HOP - SOURCE_CONTEXT - source_offset
    last = first + (frame_count + 2 * _CONTEXT_FRAMES - 1) * HOP + _WINDOW_SIZE
    samples = np.zeros(last - first, dtype=np.float32)
    start, stop = max(first, 0), min(last, len(source))
    if start < stop:
        samples[start - first:stop - first] = source[start:stop]
    return np.lib.stride_tricks.sliding_window_view(samples, _WINDOW_SIZE)[::HOP]


def restore_fricatives(mel: np.ndarray, source: np.ndarray, first_frame: int, source_offset: int = 0) -> None:
    """Shape frame-major mel at its original 10 ms timestamps using 16 kHz source PCM."""
    frame_count = len(mel)
    if not frame_count:
        return
    windows = _source_windows(source, first_frame, frame_count, source_offset)
    magnitude = np.abs(rfft(windows * _WINDOW, n=_FFT_SIZE, axis=1))
    energy = np.square(magnitude)
    high_energy = energy[:, _HIGH_BAND]
    total = np.maximum(energy.sum(axis=1), _EPSILON)
    high_share = high_energy.sum(axis=1) / total
    low_share = energy[:, _LOW_BAND].sum(axis=1) / total
    rms = np.sqrt(np.mean(np.square(windows), axis=1))

    # Require nearby low-frequency speech and shape only source frames dominated by broadband noise.
    # This keeps ordinary speech, steady hiss and quiet mic noise out of the repair.
    voiced_level = np.where(low_share > 0.65, rms, 0)
    context = np.lib.stride_tricks.sliding_window_view(voiced_level, 2 * _CONTEXT_FRAMES + 1).max(axis=1)
    center = slice(_CONTEXT_FRAMES, _CONTEXT_FRAMES + frame_count)
    level_floor = np.maximum(0.0025, context * 0.06)
    strength = (
        np.clip((high_share[center] - 0.41) / 0.22, 0, 1)
        * np.clip((0.33 - low_share[center]) / 0.16, 0, 1)
        * np.clip((rms[center] / level_floor - 1) / 0.75, 0, 1)
        * np.clip((context - 0.006) / 0.009, 0, 1)
    )
    active = np.flatnonzero(strength > 0)
    if not len(active):
        return

    candidate_energy = high_energy[_CONTEXT_FRAMES + active]
    # A narrow high-frequency cluster can still be a transient. Check its periodicity before
    # excluding it as a whistle or vowel harmonic. Require stronger high-band dominance there.
    narrow_energy = np.lib.stride_tricks.sliding_window_view(candidate_energy, 13, axis=1).sum(axis=2)
    concentration = narrow_energy.max(axis=1) / np.maximum(candidate_energy.sum(axis=1), _EPSILON)
    broadband = np.clip((0.82 - concentration) / 0.27, 0, 1)
    for index in np.flatnonzero((broadband < 1) & (high_share[_CONTEXT_FRAMES + active] >= 0.65)):
        window = windows[_CONTEXT_FRAMES + active[index]]
        centered = window - window.mean()
        correlation = np.correlate(centered, centered, mode="full")[_WINDOW_SIZE - 1:]
        # Lags at 60–333 Hz also detect repeating structure in a higher-frequency tone.
        periodicity = correlation[48:267].max() / max(correlation[0], _EPSILON)
        transient = 0.75 * np.clip((0.43 - periodicity) / 0.15, 0, 1)
        broadband[index] = max(broadband[index], transient)
    strength[active] *= broadband
    active = active[strength[active] > 0]
    if not len(active):
        return

    basis, low, high = warmup_fricative_repair()
    source_amp = magnitude[_CONTEXT_FRAMES + active] @ basis.T
    source_db = 20 * np.log10(np.maximum(source_amp, 10 ** (-115 / 20)))
    generated_db = (mel[active] + 1) * (115 / 2) - 95
    high_loss = (source_db - generated_db) @ (high / high.sum())
    low_excess = (generated_db - source_db) @ (low / low.sum())
    repair = strength[active] * np.clip((high_loss + np.maximum(low_excess, 0) - 7) / 13, 0, 1)
    high_gain = np.clip(source_db - generated_db - 2, 0, 15) * high
    low_cut = np.clip(generated_db - source_db - 2, 0, 9) * low
    change = repair[:, None] * (high_gain - low_cut) * (2 / 115)
    # Limit new values to the training range while preserving any pre-existing overshoot.
    mel[active] = np.clip(mel[active] + change, np.minimum(mel[active], -1), np.maximum(mel[active], 1))
