"""Conservative checks for one source recording and one voice conversion."""

from collections import Counter
import math
from numbers import Integral, Real
import unicodedata

import numpy as np


_MUTE_PEAK = 10 ** (-75 / 20)
_MUTE_RMS = 10 ** (-85 / 20)
_MIN_DROPOUT_MS = 180
_DEFAULT_SEARCH_MS = 500
_KNOWN_LAG_SEARCH_MS = 60
_MIN_CORRELATION = 0.55


def _pcm(samples):
    signal = np.asarray(samples)
    if signal.ndim != 1 or signal.dtype.kind not in "fiu":
        raise ValueError("Expected one-dimensional real mono PCM")
    return signal.astype(np.float64, copy=False)


def _dbfs(amplitude):
    return round(20 * math.log10(amplitude), 2) if amplitude > 0 else None


def _levels(signal, sample_rate, prefix):
    metrics = {"frames": int(signal.size), "seconds": signal.size / sample_rate,
               "peak_dbfs": None, "rms_dbfs": None, "full_scale_samples": 0,
               "nonfinite_samples": int(np.count_nonzero(~np.isfinite(signal)))}
    reasons = []
    if not signal.size:
        return metrics, [prefix + "_empty"]
    if metrics["nonfinite_samples"]:
        return metrics, [prefix + "_nonfinite"]
    magnitude = np.abs(signal)
    peak = float(magnitude.max())
    rms = peak * float(np.sqrt(np.mean(np.square(signal / peak)))) if peak else 0.0
    metrics.update(peak_dbfs=_dbfs(peak), rms_dbfs=_dbfs(rms),
                   full_scale_samples=int(np.count_nonzero(magnitude >= 1)))
    if metrics["full_scale_samples"]:
        reasons.append(prefix + "_full_scale")
    if peak <= _MUTE_PEAK or rms <= _MUTE_RMS:
        reasons.append(prefix + "_near_mute")
    return metrics, reasons


def _frame_rms(signal, window):
    frame_count = signal.size // window
    frames = signal[:frame_count * window].reshape(frame_count, window)
    return np.sqrt(np.mean(np.square(frames), axis=1))


def _envelope(rms):
    scale = max(float(np.quantile(rms, 0.8)), _MUTE_PEAK)
    return np.log1p(rms / scale)


def _align(source, candidate, frame_ms, expected_lag_ms):
    if min(source.size, candidate.size) < 30:
        return None
    source_env, candidate_env = _envelope(source), _envelope(candidate)
    expected = round(expected_lag_ms / frame_ms) if expected_lag_ms is not None else 0
    radius = round((_DEFAULT_SEARCH_MS if expected_lag_ms is None else _KNOWN_LAG_SEARCH_MS) / frame_ms)
    minimum_overlap = max(30, math.ceil(0.6 * min(source.size, candidate.size)))
    best = None
    for lag in range(expected - radius, expected + radius + 1):
        source_start, candidate_start = max(-lag, 0), max(lag, 0)
        count = min(source.size - source_start, candidate.size - candidate_start)
        if count < minimum_overlap:
            continue
        x = source_env[source_start:source_start + count]
        y = candidate_env[candidate_start:candidate_start + count]
        x_centered, y_centered = x - x.mean(), y - y.mean()
        denominator = float(np.linalg.norm(x_centered) * np.linalg.norm(y_centered))
        if denominator <= 1e-12:
            continue
        correlation = float(np.clip(np.dot(x_centered, y_centered) / denominator, -1, 1))
        # Prefer more overlap and smaller deviation from the expected lag when scores tie.
        key = (round(correlation, 8), count, -abs(lag - expected))
        if best is None or key > best[0]:
            best = (key, lag, source_start, candidate_start, count, correlation)
    if best is None:
        return None
    _, lag, source_start, candidate_start, count, correlation = best
    return {"lag_ms": round(lag * frame_ms, 3), "correlation": round(correlation, 4),
            "aligned_ms": round(count * frame_ms, 3), "reliable": correlation >= _MIN_CORRELATION,
            "source_start_frame": source_start, "candidate_start_frame": candidate_start,
            "frames": count, "frame_ms": round(frame_ms, 3)}


def _dropouts(source, candidate, alignment, frame_ms):
    source_start = alignment["source_start_frame"]
    candidate_start = alignment["candidate_start_frame"]
    count = alignment["frames"]
    converted = np.zeros_like(source)
    converted[source_start:source_start + count] = candidate[candidate_start:candidate_start + count]
    activity = max(_MUTE_PEAK, float(np.quantile(source, 0.8)) * 0.14)
    silence = max(_MUTE_PEAK, float(np.quantile(candidate, 0.8)) * 0.012)
    missing = (source >= activity) & (converted <= silence)
    edges = np.flatnonzero(np.diff(np.r_[False, missing, False]))
    return [{"start_ms": round(first * frame_ms, 3),
             "duration_ms": round((last - first) * frame_ms, 3)}
            for first, last in edges.reshape(-1, 2) if (last - first) * frame_ms >= _MIN_DROPOUT_MS]


def _normalize_text(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold()
                   if not char.isspace() and unicodedata.category(char)[0] != "P")


def _transcript_edits(reference, hypothesis):
    cost = np.empty((len(reference) + 1, len(hypothesis) + 1), dtype=np.int32)
    cost[:, 0] = np.arange(len(reference) + 1)
    cost[0, :] = np.arange(len(hypothesis) + 1)
    for i, expected in enumerate(reference, 1):
        for j, observed in enumerate(hypothesis, 1):
            cost[i, j] = min(cost[i - 1, j - 1] + int(expected != observed),
                             cost[i - 1, j] + 1, cost[i, j - 1] + 1)

    counts = {"substitutions": 0, "deletions": 0, "insertions": 0}
    positions = Counter()
    i, j = len(reference), len(hypothesis)
    while i or j:
        if i and j and cost[i, j] == cost[i - 1, j - 1] + (reference[i - 1] != hypothesis[j - 1]):
            if reference[i - 1] != hypothesis[j - 1]:
                counts["substitutions"] += 1
                positions[("reference", i - 1)] += 1
            i, j = i - 1, j - 1
        elif i and cost[i, j] == cost[i - 1, j] + 1:
            counts["deletions"] += 1
            positions[("reference", i - 1)] += 1
            i -= 1
        else:
            counts["insertions"] += 1
            positions[("insertion", i)] += 1
            j -= 1
    errors = sum(counts.values())
    return {**counts, "errors": errors, "cer": round(errors / len(reference), 6)}, positions


def compare_transcripts(reference_text, source_text, candidate_text):
    """Compare recognizer outputs against a known script, accounting for source errors."""
    provided = (reference_text, source_text, candidate_text)
    if any(text is not None and not isinstance(text, str) for text in provided):
        raise TypeError("Transcripts must be strings or None")
    if any(text is None for text in provided):
        return {"status": "unavailable", "reasons": ["recognition_missing_text"]}
    reference, source, candidate = (_normalize_text(text) for text in provided)
    if not reference:
        return {"status": "unavailable", "reasons": ["recognition_empty_reference"]}
    source_metrics, source_positions = _transcript_edits(reference, source)
    candidate_metrics, candidate_positions = _transcript_edits(reference, candidate)
    new_errors = sum((candidate_positions - source_positions).values())
    reasons = []
    if source_metrics["errors"]:
        reasons.append("recognition_source_disagrees")
    if not candidate:
        reasons.append("recognition_candidate_empty")
    if new_errors:
        reasons.append("recognition_new_errors")
    return {"status": "needs_review" if reasons else "measured", "reasons": reasons,
            "reference_characters": len(reference), "source": source_metrics,
            "candidate": candidate_metrics, "new_errors": new_errors}


def evaluate_voice(source, candidate, sample_rate=48000, *, reference_text=None,
                   source_text=None, candidate_text=None, expected_lag_ms=None):
    """Check mono PCM with a bounded lag; positive lag means the candidate is delayed.

    A sufficiently correlated overlap anchors the check for sustained near-silence.
    Transcript checks annotate the result so recognizer errors cannot reject speech.
    """
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, Integral) or sample_rate < 100:
        raise ValueError("Expected an integer sample rate of at least 100 Hz")
    if expected_lag_ms is not None and (not isinstance(expected_lag_ms, Real)
                                        or not math.isfinite(expected_lag_ms)):
        raise ValueError("Expected a finite alignment lag in milliseconds")
    source, candidate = _pcm(source), _pcm(candidate)
    source_levels, source_reasons = _levels(source, sample_rate, "source")
    candidate_levels, candidate_reasons = _levels(candidate, sample_rate, "candidate")
    recognition = compare_transcripts(reference_text, source_text, candidate_text)
    status = "invalid_source" if source_reasons else "rejected" if candidate_reasons else "needs_listening"
    reasons = source_reasons + candidate_reasons
    alignment = None

    if status == "needs_listening":
        window = round(sample_rate / 100)
        frame_ms = 1000 * window / sample_rate
        source_rms, candidate_rms = _frame_rms(source, window), _frame_rms(candidate, window)
        alignment = _align(source_rms, candidate_rms, frame_ms, expected_lag_ms)
        if alignment is None or not alignment["reliable"]:
            reasons.append("alignment_uncertain")
        else:
            alignment["dropouts"] = _dropouts(source_rms, candidate_rms, alignment, frame_ms)
            if alignment["dropouts"]:
                status = "rejected"
                reasons.append("candidate_sustained_dropout")

    return {"status": status, "reasons": reasons + recognition["reasons"],
            "source": source_levels, "candidate": candidate_levels,
            "alignment": alignment, "recognition": recognition}
