"""Fit a bounded voice mapping from rendered speech and verify it on held-out lines."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
import math
from time import monotonic

import numpy as np
import parselmouth

from .calibration import RATE, _pitch
from .voice_quality import evaluate_voice


@dataclass(frozen=True)
class AdaptationParameters:
    pitch: float
    width_low: float = 1.0
    width_high: float = 1.0
    formant: float = 0.0
    index_rate: float = 0.0


@dataclass(frozen=True)
class AdaptationBounds:
    pitch: tuple[float, float] = (-24, 24)
    width_low: tuple[float, float] = (0.65, 1.5)
    width_high: tuple[float, float] = (0.65, 1.5)
    formant: tuple[float, float] = (-2, 2)
    index_rate: tuple[float, float] = (0, 1)


@dataclass(frozen=True)
class AdaptationTarget:
    f0_st: tuple[float, float, float]
    vowel_formants_hz: Mapping[str, tuple[float, ...]] = field(default_factory=dict)
    f0_scale_st: float = 1.0
    formant_scale_st: float = 1.0


@dataclass(frozen=True)
class AdaptationMeasurement:
    f0_st: tuple[float, float, float] | None
    vowel_formants_hz: Mapping[str, tuple[float, ...]] = field(default_factory=dict)
    content_error: float | None = None
    low_similarity_fraction: float | None = None
    reasons: tuple[str, ...] = ()
    source_f0_st: tuple[float, float, float] | None = None
    contour_error_st: float | None = None
    missing_voiced_fraction: float | None = None
    lag_ms: float | None = None


@dataclass(frozen=True)
class VowelWindow:
    label: str
    start_seconds: float
    end_seconds: float


@dataclass(frozen=True)
class AdaptationTrial:
    parameters: AdaptationParameters
    stage: str
    measurements: tuple[AdaptationMeasurement, ...]
    median_error: float | None
    worst_error: float | None
    reasons: tuple[str, ...]
    seconds: float


@dataclass(frozen=True)
class AdaptationResult:
    parameters: AdaptationParameters
    status: str
    reasons: tuple[str, ...] = ()
    trials: tuple[AdaptationTrial, ...] = ()


_STEPS = {"pitch": 1.0, "width_low": 0.16, "width_high": 0.16, "formant": 0.5, "index_rate": 0.22}
_INTERACTIONS = (("width_low", "formant"), ("width_high", "formant"), ("formant", "index_rate"),
                 ("width_low", "width_high"), ("pitch", "width_low"), ("pitch", "width_high"))
_QUALITY_LIMITS = {"missing_voiced_fraction": 0.22, "contour_error_st": 2.0, "lag_ms": 55}
_QUALITY_MARGINS = {"missing_voiced_fraction": 0.05, "contour_error_st": 0.35, "lag_ms": 20,
                    "content_error": 0.05}


def f0_percentiles(f0_hz):
    """Return P10/P50/P90 as semitones above 1 Hz, using voiced frames only."""
    frequencies = np.asarray(f0_hz)
    voiced = frequencies[np.isfinite(frequencies) & (frequencies > 0)]
    if voiced.size < 30:
        return None
    return tuple(float(value) for value in np.percentile(12 * np.log2(voiced), [10, 50, 90]))


def _bound(parameters, bounds):
    values = {}
    for name in _STEPS:
        minimum, maximum = getattr(bounds, name)
        value = getattr(parameters, name)
        if not all(map(math.isfinite, (minimum, maximum, value))) or minimum > maximum:
            raise ValueError(f"Invalid adaptation range for {name}")
        values[name] = round(min(maximum, max(minimum, value)), 6)
    return AdaptationParameters(**values)


def initial_parameters(source_f0_st, target, baseline, bounds=AdaptationBounds()):
    if not _has_f0(source_f0_st) or target is None or not _has_f0(target.f0_st):
        return _bound(baseline, bounds)
    low, center, high = source_f0_st
    target_low, target_center, target_high = target.f0_st
    return _bound(replace(
        baseline, pitch=target_center - center,
        width_low=(target_center - target_low) / (center - low) if center - low >= 0.5 else baseline.width_low,
        width_high=(target_high - target_center) / (high - center) if high - center >= 0.5 else baseline.width_high,
    ), bounds)


def _has_f0(values):
    return (values is not None and len(values) == 3 and all(math.isfinite(value) for value in values)
            and values[0] <= values[1] <= values[2])


def _matched_formants(output, pitch, windows, lag_ms):
    if not windows or lag_ms is None:
        return {}
    burg = parselmouth.Sound(output, sampling_frequency=RATE).to_formant_burg(time_step=0.01)
    by_vowel = {}
    offset = lag_ms / 1000.0
    for window in windows:
        start, end = window.start_seconds + offset, window.end_seconds + offset
        if not 0 <= start < end <= len(output) / RATE:
            continue
        for fraction in (0.35, 0.5, 0.65):
            moment = start + (end - start) * fraction
            frame = int(moment * 100)
            if frame >= len(pitch) or pitch[frame] <= 0:
                continue
            row = tuple(burg.get_value_at_time(number, moment) for number in (1, 2, 3))
            if all(math.isfinite(value) and value > 0 for value in row) and row[0] < row[1] < row[2]:
                by_vowel.setdefault(window.label, []).append(row)
    return {label: tuple(float(value) for value in np.median(rows, axis=0))
            for label, rows in by_vowel.items() if len(rows) >= 3}


def _aligned_contour(source, output, alignment):
    if not alignment or not alignment["reliable"]:
        return None, None, None
    start, stop = alignment["source_start_frame"], alignment["candidate_start_frame"]
    size = min(alignment["frames"], len(source) - start, len(output) - stop)
    if size < 20:
        return None, None, alignment["lag_ms"]
    original, converted = source[start:start + size], output[stop:stop + size]
    shared = (original > 0) & (converted > 0)
    voiced_count = int(np.count_nonzero(original))
    if not voiced_count:
        return None, None, alignment["lag_ms"]
    missing = 1 - np.count_nonzero(shared) / voiced_count
    if np.count_nonzero(shared) < 20:
        return None, missing, alignment["lag_ms"]
    # Compare short-term contours. A smooth overall range adjustment remains possible.
    steps = shared[1:] & shared[:-1]
    shape = None
    if np.count_nonzero(steps) >= 15:
        original_delta = 12 * np.log2(original[1:][steps] / original[:-1][steps])
        converted_delta = 12 * np.log2(converted[1:][steps] / converted[:-1][steps])
        shape = float(np.percentile(np.abs(original_delta - converted_delta), 90))
    return shape, missing, alignment["lag_ms"]


def measure_rendered(source_pcm, output_pcm, *, vowel_windows=(), low_similarity_fraction=None,
                     recognize=None, reference_text=None, source_text=None):
    if recognize is not None and reference_text is not None and source_text is None:
        source_text = recognize(source_pcm)
    candidate_text = recognize(output_pcm) if recognize is not None and source_text is not None else None
    check = evaluate_voice(source_pcm, output_pcm, expected_lag_ms=0, reference_text=reference_text,
                           source_text=source_text, candidate_text=candidate_text)
    reasons = [reason for reason in check["reasons"] if not reason.startswith("recognition_")]
    if check["status"] != "needs_listening":
        return AdaptationMeasurement(None, reasons=tuple(reasons))
    source_pitch, output_pitch = _pitch(source_pcm), _pitch(output_pcm)
    shape, missing, lag = _aligned_contour(source_pitch, output_pitch, check["alignment"])
    output_f0_st = f0_percentiles(output_pitch)
    source_f0_st = f0_percentiles(source_pitch)
    if source_f0_st is None or output_f0_st is None:
        reasons.append("insufficient_voiced_f0")
    if abs(len(output_pcm) - len(source_pcm)) > RATE * 0.06:
        reasons.append("duration_mismatch")
    recognition = check["recognition"]
    characters = recognition.get("reference_characters", 0)
    return AdaptationMeasurement(
        output_f0_st, _matched_formants(output_pcm, output_pitch, vowel_windows, lag),
        recognition["new_errors"] / characters if characters else None, low_similarity_fraction,
        tuple(reasons), source_f0_st=source_f0_st, contour_error_st=shape,
        missing_voiced_fraction=missing, lag_ms=lag,
    )


def _formant_error(actual, target):
    distances = []
    for label, frequencies in target.items():
        observed = actual.get(label, ())
        if len(frequencies) != len(observed) or not frequencies:
            continue
        if not all(math.isfinite(value) and value > 0 for value in (*observed, *frequencies)):
            continue
        distances.extend(abs(12 * math.log2(actual_value / target_value))
                         for actual_value, target_value in zip(observed, frequencies))
    return float(np.median(distances)) if distances else None


def _usable_fraction(value):
    return value is not None and math.isfinite(value) and 0 <= value <= 1


def _score(parameters, measurements, target, evidence):
    errors = []
    reasons = []
    for measurement in measurements:
        reasons.extend(measurement.reasons)
        for key, limit in _QUALITY_LIMITS.items():
            value = getattr(measurement, key)
            if value is not None and (not math.isfinite(value) or abs(value) > limit):
                reasons.append(key)
        if not _has_f0(measurement.f0_st):
            reasons.append("insufficient_voiced_f0")
            continue
        low, center, high = measurement.f0_st
        ideal_low, ideal_center, ideal_high = target.f0_st
        # P50 expresses center and the two residuals give the tails independent weight.
        error = (abs(center - ideal_center) + 0.5 * abs((center - low) - (ideal_center - ideal_low))
                 + 0.5 * abs((high - center) - (ideal_high - ideal_center))) / target.f0_scale_st
        if evidence["formant"]:
            formant_error = _formant_error(measurement.vowel_formants_hz, target.vowel_formants_hz)
            if formant_error is None:
                reasons.append("vowel_match_unavailable")
            else:
                error += 0.35 * formant_error / target.formant_scale_st
        if evidence["index_rate"]:
            similarity = measurement.low_similarity_fraction
            if not _usable_fraction(similarity):
                reasons.append("retrieval_evidence_unavailable")
            else:
                error += 1.75 * parameters.index_rate * similarity
        # Reference-script deviations supplement acoustic checks. Some files have no script.
        if measurement.content_error is not None and math.isfinite(measurement.content_error):
            error += 4 * measurement.content_error
        errors.append(error)
    if reasons or not errors:
        return None, None, tuple(dict.fromkeys(reasons or ("measurement_unavailable",)))
    return float(np.median(errors)), max(errors), ()


def _worsened(trial, reference):
    for actual, prior in zip(trial.measurements, reference.measurements):
        for key, margin in _QUALITY_MARGINS.items():
            before, after = getattr(prior, key), getattr(actual, key)
            if before is None:
                continue
            if after is None or abs(after) > abs(before) + margin:
                return True
    return False


def _probe(anchor, bounds, **adjustments):
    return _bound(replace(anchor, **{name: getattr(anchor, name) + offset
                                     for name, offset in adjustments.items()}), bounds)


def _rank(trial):
    if trial.median_error is None:
        return math.inf, math.inf
    return trial.median_error, trial.worst_error


def solve_adaptation(start, target, tuning, holdout, oracle, *, baseline=None, bounds=AdaptationBounds(),
                     max_trials=24, max_seconds=240, cancel=None, progress=None):
    """Run a deterministic search with reserved independent repetitions and validation.

    The oracle renders each requested segment and returns a measurement per segment.
    Time is checked between calls. The oracle should honor cancellation during rendering.
    """
    baseline = _bound(start if baseline is None else baseline, bounds)
    start = _bound(start, bounds)
    if target is None or not _has_f0(target.f0_st):
        return AdaptationResult(baseline, "target_unavailable", ("target_f0_unavailable",))
    if not all(math.isfinite(scale) and scale > 0 for scale in (target.f0_scale_st, target.formant_scale_st)):
        raise ValueError("Adaptation target scales must be finite and positive")
    if not tuning or not holdout:
        return AdaptationResult(baseline, "fallback", ("independent_segments_unavailable",))
    if max_trials < 5 or not math.isfinite(max_seconds) or max_seconds <= 0:
        raise ValueError("Adaptation needs at least five trials and a positive time budget")

    deadline = monotonic() + max_seconds
    trials = []
    evidence = {"formant": False, "index_rate": False}

    def cancelled():
        return cancel is not None and cancel.is_set()

    def measure(parameters, segments, stage):
        started = monotonic()
        if cancelled() or started >= deadline or len(trials) >= max_trials:
            return None
        try:
            measurements = tuple(oracle(parameters, segments))
        except (OSError, ValueError, RuntimeError):
            measurements = ()
        if len(measurements) != len(segments):
            measurements = (AdaptationMeasurement(None, reasons=("render_measurement_failed",)),)
        median, worst, reasons = _score(parameters, measurements, target, evidence)
        trial = AdaptationTrial(parameters, stage, measurements, median, worst, reasons, monotonic() - started)
        trials.append(trial)
        if progress is not None:
            progress(len(trials), max_trials)
        return trial

    def result(trial, status, reasons=()):
        if cancelled():
            return AdaptationResult(baseline, "cancelled", ("cancelled",), tuple(trials))
        return AdaptationResult(trial.parameters if trial else baseline, status, reasons, tuple(trials))

    first = measure(baseline, holdout, "baseline_holdout")
    tuning_base = measure(baseline, tuning, "baseline_tuning")
    if first is None or tuning_base is None:
        return result(None, "fallback", ("time_budget_exhausted",))
    for name, available in (
        ("formant", lambda row: _formant_error(row.vowel_formants_hz, target.vowel_formants_hz) is not None),
        ("index_rate", lambda row: _usable_fraction(row.low_similarity_fraction) and _usable_fraction(row.content_error)),
    ):
        evidence[name] = all(available(row) for row in (*first.measurements, *tuning_base.measurements))
    locked = tuple(f"{name}_evidence_unavailable" for name, available in evidence.items() if not available)
    for i, trial in enumerate(trials):
        median, worst, reasons = _score(baseline, trial.measurements, target, evidence)
        trials[i] = replace(trial, median_error=median, worst_error=worst, reasons=reasons)
    first, tuning_base = trials
    repeated = measure(baseline, holdout, "baseline_repeat")
    if repeated is None:
        return result(first, "fallback", (*locked, "repeat_unavailable"))
    baseline_reasons = (*first.reasons, *repeated.reasons)
    if baseline_reasons:
        return result(first, "fallback", tuple(dict.fromkeys((*locked, *baseline_reasons))))
    noise = abs(first.median_error - repeated.median_error)
    minimum_gain = max(0.06, noise * 1.25)
    # Reserve measured time for independent validation even when rendering is slow.
    tuning_seconds = tuning_base.seconds
    validation_seconds = max(first.seconds, repeated.seconds)
    search_deadline = deadline - validation_seconds

    start = replace(start, **{name: getattr(baseline, name) for name, available in evidence.items() if not available})
    seen = {baseline}
    steps = {name: step for name, step in _STEPS.items()
             if evidence.get(name, True) and (limits := getattr(bounds, name))[0] < limits[1]}
    evaluations = {baseline: tuning_base}
    ranked = []
    anchor = tuning_base

    def offer(parameters):
        nonlocal anchor, tuning_seconds
        if parameters in evaluations:
            return evaluations[parameters]
        if (parameters in seen or len(trials) >= max_trials - 2
                or monotonic() + tuning_seconds >= search_deadline):
            return None
        seen.add(parameters)
        trial = measure(parameters, tuning, "search")
        if trial is None:
            return None
        tuning_seconds = (tuning_seconds + trial.seconds) / 2
        evaluations[parameters] = trial
        if not trial.reasons and not _worsened(trial, tuning_base):
            ranked.append(trial)
            if _rank(trial) < _rank(anchor):
                anchor = trial
        return trial

    offer(start)
    for _ in range(2):
        origin = anchor.parameters
        directions = {}
        for name, step in steps.items():
            axis_trials = [(sign, offer(_probe(origin, bounds, **{name: sign * step}))) for sign in (1, -1)]
            available = [(sign, trial) for sign, trial in axis_trials
                         if trial is not None and getattr(trial.parameters, name) != getattr(origin, name)]
            if available:
                directions[name] = min(available, key=lambda pair: _rank(pair[1]))[0]
        # Probe each interaction once in the directions suggested by its axis trials.
        # A second pass can explore its opposite directions around the new best point.
        for first_axis, second_axis in _INTERACTIONS:
            if first_axis in directions and second_axis in directions:
                offer(_probe(origin, bounds, **{
                    first_axis: directions[first_axis] * steps[first_axis],
                    second_axis: directions[second_axis] * steps[second_axis],
                }))
        if len(trials) >= max_trials - 2 or cancelled() or monotonic() >= deadline:
            break
        if anchor.parameters == origin:
            # A flat response may be engine quantization. Probe a wider step once.
            steps = {name: step * 1.5 for name, step in steps.items()}
        else:
            steps = {name: step / 2 for name, step in steps.items()}

    baseline_error = min(first.median_error, repeated.median_error)
    baseline_worst = min(first.worst_error, repeated.worst_error)
    candidates = sorted(ranked, key=_rank)
    for candidate in candidates[:2]:
        held = measure(candidate.parameters, holdout, "validation")
        if held is None:
            break
        if (not held.reasons and held.median_error < baseline_error - minimum_gain
                and held.worst_error <= baseline_worst + max(0.15, noise * 1.25)
                and not _worsened(held, first) and not _worsened(held, repeated)):
            return result(held, "adapted", locked)
    reason = "time_budget_exhausted" if monotonic() >= deadline else "holdout_no_material_improvement"
    return result(first, "fallback", (*locked, reason))
