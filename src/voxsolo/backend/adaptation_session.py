"""Measure a recording and evaluate candidate settings on the RVC render path."""

from dataclasses import dataclass, replace

import numpy as np

from .adaptation import (AdaptationBounds, AdaptationMeasurement, AdaptationParameters, AdaptationTarget,
                         initial_parameters, measure_rendered, solve_adaptation)
from .calibration import RATE, SEED, CalibrationConfig, _pitch
from .engines.pitch import DriftSettings, PitchMapping
from .session.file_conversion import ConvertedAudio, convert_audio


@dataclass(frozen=True)
class AdaptedRecording:
    config: CalibrationConfig
    preview: np.ndarray | None
    analysis: dict


def _source_profile(clips):
    # Use evenly sampled evidence per clip so a long passage cannot drown out
    # the other speaking registers. Reject isolated tracks and collapsed ranges.
    segments = []
    for clip in clips:
        pitch = _pitch(clip.pcm)
        valid = pitch[(pitch >= 65) & (pitch <= 550)]
        if len(valid) >= 180:
            segments.append(12 * np.log2(valid))
    if len(segments) != len(clips) or len(segments) < 3 or sum(map(len, segments)) < 1500:
        return None
    weighted = [np.quantile(segment, np.linspace(0.01, 0.99, 99)) for segment in segments]
    quantiles = tuple(float(value) for value in np.quantile(np.concatenate(weighted), (0.1, 0.5, 0.9)))
    if min(quantiles[1] - quantiles[0], quantiles[2] - quantiles[1]) < 0.2:
        return None
    for skip in range(len(weighted)):
        reduced = np.concatenate(weighted[:skip] + weighted[skip + 1:])
        if np.max(np.abs(np.quantile(reduced, (0.1, 0.5, 0.9)) - quantiles)) > 2.0:
            return None
    return quantiles


def adapt_recording(tuning, holdout, reference, baseline, engine_factory, cancel, *, realtime=False,
                    recognize=None, excluded=(), progress=None):
    analysis = {"status": "insufficient_speech", "reference": reference.profile_id, "trials": 0}
    source_f0 = _source_profile(tuning) if not cancel.is_set() and holdout else None
    if source_f0 is None or cancel.is_set():
        return AdaptedRecording(baseline, None, analysis)

    target = AdaptationTarget(tuple(float(value) for value in 12 * np.log2(reference.pitch_hz)),
                              dict(reference.vowel_formants_hz or ()))
    bounds = AdaptationBounds(**dict(reference.model_bounds or ()))
    if not baseline.index_rate:
        bounds = replace(bounds, index_rate=(0.0, 0.0))
    base = AdaptationParameters(float(baseline.pitch), formant=baseline.formant, index_rate=baseline.index_rate)
    initial = initial_parameters(source_f0, target, base, bounds)
    engine = None
    rendered = {}
    transcripts = {}
    if recognize is not None:
        for clip in (*tuning, *holdout):
            if cancel.is_set():
                return AdaptedRecording(baseline, None, analysis)
            if clip.text:
                transcripts[id(clip)] = recognize(clip.pcm)

    def config(parameters):
        low, center, high = source_f0
        mapping = PitchMapping(center, center + parameters.pitch, parameters.width_low, parameters.width_high)
        drift = DriftSettings(low, high) if realtime else None
        return CalibrationConfig(int(round(parameters.pitch)), parameters.index_rate, parameters.formant,
                                 baseline.context_ms, mapping, drift, reference.fingerprint)

    def measure(parameters, segments):
        nonlocal engine
        adjustment = config(parameters)
        if parameters != base and adjustment in excluded:
            return tuple(AdaptationMeasurement(None, reasons=("already_auditioned",)) for _ in segments)
        if engine is None:
            engine = engine_factory(baseline)
        if engine is None or cancel.is_set():
            return ()
        engine.configure_calibration(pitch=adjustment.pitch, index_rate=adjustment.index_rate,
                                     formant=adjustment.formant, context_ms=adjustment.context_ms)
        # Keep the measured legacy baseline on the original scalar pitch path.
        engine.set_pitch_mapping(None if parameters == base else adjustment.mapping)
        measurements = []
        for clip in segments:
            if cancel.is_set():
                return ()
            engine.set_retrieval_diagnostics(True)
            engine.torch.manual_seed(SEED)
            audio = ConvertedAudio(None, clip.pcm, RATE)
            converted = convert_audio(audio, engine, cancel)
            if converted is None:
                return ()
            retrieval = engine.retrieval_diagnostics()
            rows = retrieval["query_rows"]
            measurements.append(measure_rendered(
                clip.pcm, converted.pcm, low_similarity_fraction=(
                    retrieval["near_ties"] / rows if rows else 0.0 if parameters.index_rate == 0 else None
                ),
                recognize=recognize if clip.text else None, reference_text=clip.text,
                source_text=transcripts.get(id(clip)),
            ))
            if realtime and parameters != base and clip is holdout[0]:
                rendered[parameters] = converted.pcm
        return tuple(measurements)

    result = solve_adaptation(initial, target, tuning, holdout, measure, bounds=bounds, baseline=base,
                              cancel=cancel, max_trials=16, max_seconds=200, progress=progress)
    selected = result.parameters
    analysis.update(status=result.status, trials=len(result.trials), reasons=list(result.reasons),
                    source_f0_hz=[round(2 ** (point / 12), 2) for point in source_f0],
                    target_f0_hz=list(reference.pitch_hz), target_certified=reference.supports_automatic(
                        "realtime" if realtime else "file"))
    chosen = baseline if selected is None or selected == base else config(selected)
    return AdaptedRecording(chosen, rendered.get(selected), analysis)
