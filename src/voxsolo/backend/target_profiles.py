"""Measured natural voice references for the local calibration solver."""

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
import json
import logging
from math import isfinite

from voxsolo.shared.voices import DEFAULT_VOICE, Voice

log = logging.getLogger(__name__)
_P231_DATA = "p231-vctk-0.92.json"


@dataclass(frozen=True)
class TargetProfile:
    profile_id: str
    fingerprint: str
    model_sha256: str
    index_sha256: str
    pitch_hz: tuple[float, float, float]
    pitch_hz_ci95: tuple[tuple[float, float], ...]
    utterance_count: int
    sample_seconds: float
    sample_sha256: str
    vowel_formants_hz: tuple[tuple[str, tuple[float, ...]], ...] | None = None
    model_bounds: tuple[tuple[str, tuple[float, float]], ...] | None = None
    verified_modes: frozenset[str] = frozenset()
    utterance_center_hz: tuple[float, float, float] | None = None

    @property
    def has_pitch_reference(self) -> bool:
        return True

    @property
    def has_timbre_reference(self) -> bool:
        return self.vowel_formants_hz is not None

    def supports_automatic(self, mode: str) -> bool:
        return mode in self.verified_modes


@lru_cache(maxsize=1)
def _p231_profile() -> TargetProfile | None:
    try:
        raw = files("voxsolo.backend").joinpath("profiles", _P231_DATA).read_bytes()
        data = json.loads(raw)
        if data["schema"] != 1 or data["voice_id"] != DEFAULT_VOICE:
            raise ValueError("unsupported target profile")
        pitch = data["pitch"]
        quantiles = tuple(pitch["utterance_balanced_hz"])
        intervals = tuple(tuple(bounds) for bounds in pitch["utterance_bootstrap_ci95_hz"])
        if (len(quantiles) != 3 or len(intervals) != 3
                or not all(isfinite(v) for v in quantiles)
                or not 0 < quantiles[0] < quantiles[1] < quantiles[2]
                or any(len(bounds) != 2 or not 0 < bounds[0] <= value <= bounds[1]
                       or not all(isfinite(v) for v in bounds)
                       for value, bounds in zip(quantiles, intervals, strict=True))):
            raise ValueError("invalid target pitch quantiles")
        canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return TargetProfile(
            profile_id=data["profile_id"], fingerprint=sha256(canonical.encode("utf-8")).hexdigest(),
            model_sha256=data["model_sha256"], index_sha256=data["index_sha256"], pitch_hz=quantiles,
            pitch_hz_ci95=intervals, utterance_count=data["utterance_count"], sample_seconds=data["sample_seconds"],
            sample_sha256=data["sample_sha256"], utterance_center_hz=tuple(pitch["utterance_center_hz"]),
        )
    except (OSError, KeyError, TypeError, ValueError) as error:
        log.warning("Target voice reference unavailable: %s", error)
        return None


def get_target_profile(
    voice: Voice | str, *, model_sha256: str | None = None, index_sha256: str | None = None,
) -> TargetProfile | None:
    """Return a reference only for the matching model and index versions."""
    if isinstance(voice, Voice):
        voice_id, model_sha256, index_sha256 = voice.id, voice.model_sha256, voice.index_sha256
    else:
        voice_id = voice
    if voice_id != DEFAULT_VOICE or not model_sha256 or not index_sha256:
        return None
    profile = _p231_profile()
    if profile and (profile.model_sha256, profile.index_sha256) == (model_sha256.lower(), index_sha256.lower()):
        return profile
    return None
