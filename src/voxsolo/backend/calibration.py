"""Bounded, in-memory RVC parameter trials and independent holdout checks."""

from dataclasses import dataclass, replace
import logging
from random import SystemRandom
from time import perf_counter
from typing import TYPE_CHECKING

import numpy as np
import parselmouth

from .voice_quality import evaluate_voice

if TYPE_CHECKING:
    from .engines.pitch import DriftSettings, PitchMapping


RATE = 48000
SEED = 42
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CalibrationClip:
    pcm: np.ndarray
    text: str | None = None


@dataclass(frozen=True)
class CalibrationConfig:
    pitch: int
    index_rate: float
    formant: float = 0
    context_ms: int = 1000
    mapping: "PitchMapping | None" = None
    drift: "DriftSettings | None" = None
    target_fingerprint: str | None = None


@dataclass(frozen=True)
class CalibrationCandidate:
    id: str
    config: CalibrationConfig
    preview: np.ndarray


@dataclass(frozen=True)
class CalibrationResult:
    status: str
    candidates: tuple[CalibrationCandidate, ...] = ()
    reasons: tuple[str, ...] = ()
    trials: tuple[dict, ...] = ()


class _Cancelled(Exception):
    pass


def _check_cancel(cancel):
    if cancel.is_set():
        raise _Cancelled


def _pitch(pcm):
    pitch = parselmouth.Sound(pcm, sampling_frequency=RATE).to_pitch(
        time_step=0.01, pitch_floor=65, pitch_ceiling=550
    )
    contour = np.zeros((len(pcm) + 479) // 480)
    start = round(pitch.x1 * 100)
    contour[start:start + pitch.nx] = pitch.selected_array["frequency"][:len(contour) - start]
    return contour


def _prepare(clips, recognize, cancel):
    prepared = []
    for clip in clips:
        _check_cancel(cancel)
        pcm = np.ascontiguousarray(clip.pcm, dtype=np.float32)
        if pcm.ndim != 1 or not RATE <= len(pcm) <= 30 * RATE:
            return [], ("source_duration",)
        signal = evaluate_voice(pcm, pcm)
        if signal["status"] == "invalid_source":
            return [], tuple(reason for reason in signal["reasons"] if reason.startswith("source_"))
        contour = _pitch(pcm)
        if np.count_nonzero(contour) < 30:
            return [], ("source_insufficient_speech",)
        transcript = recognize(pcm) if recognize is not None and clip.text else None
        if transcript is not None and not transcript.strip():
            return [], ("source_unrecognized",)
        prepared.append((pcm, contour, clip.text, transcript))
    return prepared, ()


def _render(engine, pcm, cancel):
    engine.reset()
    engine.torch.manual_seed(SEED)
    block = engine.block_frames
    lag = engine.algorithm_hold_frames
    padded = np.pad(pcm, (0, (-(len(pcm) + lag)) % block + lag))
    out = np.empty_like(padded)
    timings = []
    for offset in range(0, len(padded), block):
        _check_cancel(cancel)
        started = perf_counter()
        out[offset:offset + block] = engine.process(padded[offset:offset + block])
        timings.append(1000 * (perf_counter() - started))
    return out[lag:lag + len(pcm)], timings[2:] or timings


def _contour_difference(source, candidate, alignment):
    if not alignment or not alignment["reliable"]:
        return None, None
    start = alignment["source_start_frame"]
    stop = alignment["candidate_start_frame"]
    size = min(alignment["frames"], len(source) - start, len(candidate) - stop)
    original = source[start:start + size]
    converted = candidate[stop:stop + size]
    voiced = original > 0
    shared = voiced & (converted > 0)
    if np.count_nonzero(shared) < 20:
        return None, None
    shift = 12 * np.log2(converted[shared] / original[shared])
    shape_error = float(np.median(np.abs(shift - np.median(shift))))
    missing = 1 - np.count_nonzero(shared) / np.count_nonzero(voiced)
    return round(shape_error, 3), round(missing, 3)


def _preview(pcm, source):
    voiced = np.flatnonzero(source)
    start = max(0, int(voiced[0]) * 480 - RATE // 4)
    end = min(int(voiced[-1]) * 480 + RATE // 2, start + 12 * RATE)
    clip = pcm[start:end].copy()
    rms = float(np.sqrt(np.mean(np.square(clip, dtype=np.float64))))
    if rms > 0:
        clip *= min(1 / (10 * rms), 0.95 / float(np.max(np.abs(clip))))
    return clip


def _trial(config, clips, configure_engine, recognize, cancel, stage, require_realtime):
    row = {"config": config, "stage": stage, "checks": [], "reasons": []}
    preview = None
    try:
        _check_cancel(cancel)
        engine = configure_engine(config)
        timings = []
        for pcm, contour, script, transcript in clips:
            converted, block_times = _render(engine, pcm, cancel)
            timings.extend(block_times)
            output_text = recognize(converted) if recognize is not None and transcript is not None else None
            check = evaluate_voice(pcm, converted, expected_lag_ms=0, reference_text=script,
                                   source_text=transcript, candidate_text=output_text)
            if check["status"] == "needs_listening":
                check["contour_error_st"], check["missing_voiced_fraction"] = _contour_difference(
                    contour, _pitch(converted), check["alignment"]
                )
                if preview is None:
                    preview = _preview(converted, contour)
            else:
                row["reasons"].extend(check["reasons"])
            row["checks"].append(check)
        for percentile in (50, 95, 99):
            row[f"processing_p{percentile}_ms"] = round(float(np.percentile(timings, percentile)), 2)
        row["deadline_misses"] = sum(time >= engine.block_ms for time in timings)
        row["measured_blocks"] = len(timings)
        if require_realtime and row["processing_p95_ms"] >= engine.block_ms * 0.8:
            row["reasons"].append("processing_too_slow")
    except (OSError, ValueError, RuntimeError):
        log.exception("RVC calibration trial failed")
        row["reasons"].append("conversion_failed")
    return row, preview


def _rank(row, pitch):
    checks = row["checks"]
    errors = [check["recognition"].get("new_errors", 0) for check in checks]
    contour = [check.get("contour_error_st") for check in checks]
    missing = [check.get("missing_voiced_fraction") for check in checks]
    mean_contour = sum(value if value is not None else 2 for value in contour) / len(checks)
    mean_missing = sum(value if value is not None else 0.5 for value in missing) / len(checks)
    return (sum(errors), round(mean_missing, 1), round(mean_contour * 2),
            abs(row["config"].pitch - pitch), row["processing_p95_ms"])


def _adjustments(row):
    config = row["config"]
    if any(check.get("missing_voiced_fraction") is not None and check["missing_voiced_fraction"] >= 0.2
           for check in row["checks"]):
        return (replace(config, context_ms=2500), replace(config, formant=0.5))
    return (replace(config, formant=-0.5), replace(config, formant=0.5))


def run_calibration(tuning, holdout, build_engine, *, pitch, index_rate, cancel,
                    progress=None, recognize=None, excluded=(), quick=False, require_realtime=True):
    """Return up to two independent previews, in ranked order for file conversion."""
    trials = []
    if not tuning or not holdout:
        return CalibrationResult("invalid_source", reasons=("source_missing_segments",))
    try:
        prepared, reasons = _prepare(tuning, recognize, cancel)
        if reasons:
            return CalibrationResult("invalid_source", reasons=reasons)

        pitches = dict.fromkeys(max(-24, min(24, pitch + delta)) for delta in (0, -1, 1))
        rates = (index_rate, 0.0) if index_rate > 0 else (0.0,)
        initial = [CalibrationConfig(value, index_rate) for value in pitches]
        if index_rate > 0:
            initial += [CalibrationConfig(value, 0.0) for value in ((pitch,) if quick else pitches)]
        # Keep rejected configurations out of the next listening round. When the
        # centre is exhausted, try the closest pitch outside the original range.
        configs = [config for config in initial if config not in excluded]
        for delta in (-2, 2, -3, 3):
            if len(configs) == len(initial):
                break
            for rate in rates:
                config = CalibrationConfig(max(-24, min(24, pitch + delta)), rate)
                if config not in configs and config not in excluded:
                    configs.append(config)
                if len(configs) == len(initial):
                    break

        base = CalibrationConfig(pitch, index_rate)
        adjustment_limit = 1 if quick else 2
        total = len(configs) + 2 * adjustment_limit + (2 if require_realtime else 3)
        engine = None

        def reuse_engine(config):
            nonlocal engine
            if engine is None:
                engine = build_engine(replace(config, index_rate=index_rate))
            engine.configure_calibration(pitch=config.pitch, index_rate=config.index_rate,
                                         formant=config.formant, context_ms=config.context_ms)
            return engine

        def trial(config, clips, stage):
            nonlocal engine
            row, preview = _trial(config, clips, reuse_engine, recognize, cancel, stage, require_realtime)
            if "conversion_failed" in row["reasons"]:
                engine = None
            trials.append(row)
            if progress:
                progress(len(trials), total)
            return row, preview

        contenders = [trial(config, prepared, "initial")[0] for config in configs]
        contenders = [row for row in contenders if not row["reasons"]]
        contenders.sort(key=lambda row: _rank(row, pitch))
        for row in contenders[:adjustment_limit]:
            for config in _adjustments(row):
                if config not in excluded and all(earlier["config"] != config for earlier in trials):
                    adjusted, _ = trial(config, prepared, "adjusted")
                    if not adjusted["reasons"]:
                        contenders.append(adjusted)

        finalists = sorted(contenders, key=lambda row: _rank(row, pitch))[:2]
        if not require_realtime and all(row["config"] != base for row in finalists):
            base_trial = next((row for row in contenders if row["config"] == base), None)
            if base_trial is not None:
                finalists.append(base_trial)
        viable = []
        if finalists:
            held, reasons = _prepare(holdout, recognize, cancel)
            if reasons:
                return CalibrationResult("invalid_source", reasons=reasons, trials=tuple(trials))
            for row in finalists:
                checked, preview = trial(row["config"], held, "holdout")
                if checked["reasons"]:
                    continue
                viable.append((checked, preview))
        if not require_realtime:
            # The holdout measures how the trial carries over to other speech.
            # Prefer the voice baseline when technical scores are equivalent.
            viable.sort(key=lambda item: (_rank(item[0], pitch)[:3], item[0]["config"] != base))
        candidates = []
        for checked, preview in viable:
            if candidates and np.allclose(candidates[0].preview, preview, atol=0.001, rtol=0.05):
                continue
            candidates.append(CalibrationCandidate(str(len(candidates) + 1), checked["config"], preview))
            if len(candidates) == 2:
                break
        _check_cancel(cancel)
        if progress:
            progress(len(trials), len(trials))
        reasons = tuple(dict.fromkeys(reason for row in trials for reason in row["reasons"]))
        if require_realtime:
            SystemRandom().shuffle(candidates)
        anonymous = tuple(replace(candidate, id=str(i)) for i, candidate in enumerate(candidates, 1))
        return CalibrationResult("needs_listening" if candidates else "rejected", anonymous,
                                 () if candidates else reasons or ("no_new_settings",), tuple(trials))
    except _Cancelled:
        return CalibrationResult("cancelled", trials=tuple(trials))
