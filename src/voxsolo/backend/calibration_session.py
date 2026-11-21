"""In-memory calibration audio and persistence for explicitly selected settings."""

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from tempfile import NamedTemporaryFile
from time import monotonic


log = logging.getLogger(__name__)
_RATE = 48000
_VERSION = 1
PROMPTS = (
    {"id": "tuning", "seconds": 7, "text": "下班后我想买瓶水，你也一起去吗？"},
    {"id": "holdout", "seconds": 6, "text": "雨要是下大了，我们就晚点出发吧。"},
)


def capture_clips(audio, device, cancel, prompt):
    from .calibration import CalibrationClip
    from .session.buffer import PcmBuffer
    import numpy as np

    ring = PcmBuffer(_RATE)
    overflows = 0

    def consume(data, overflow):
        nonlocal overflows
        overflows += int(overflow)
        ring.write(data)

    clips = []
    with audio.capture(device, consume) as stream:
        for item in PROMPTS:
            if cancel.is_set():
                return None
            prompt(dict(item))
            pcm = np.empty(item["seconds"] * _RATE, dtype=np.float32)
            written = 0
            deadline = monotonic() + item["seconds"] + 3
            while written < len(pcm):
                if cancel.is_set():
                    return None
                if not stream.active or monotonic() >= deadline:
                    raise RuntimeError("校准录音中断，请检查麦克风后重试")
                written += ring.read_into(pcm[written:])
                if written < len(pcm):
                    cancel.wait(0.01)
            clips.append(CalibrationClip(pcm, item["text"]))
    if overflows or ring.dropped:
        raise RuntimeError("校准录音有断音，请重新录制")
    return [clips[0]], [clips[1]]


def play_preview(audio, device, waveform, cancel):
    cursor = 0

    def fill(target, underflow):
        nonlocal cursor
        target.fill(0)
        if cancel.is_set():
            return
        count = min(len(target), len(waveform) - cursor)
        target[:count] = waveform[cursor:cursor + count]
        cursor += count

    with audio.playback(device, fill) as stream:
        deadline = monotonic() + len(waveform) / _RATE + 3
        while cursor < len(waveform) and not cancel.wait(0.01):
            if not stream.active or monotonic() >= deadline:
                raise RuntimeError("试听中断，请检查耳机后重试")
        cancel.wait(max(0.1, float(stream.latency)))


def profile_key(voice, device, block_ms):
    from .engines.rvc import UPSTREAM_REVISION

    return {"voice_id": voice.id, "model_sha256": voice.model_sha256, "index_sha256": voice.index_sha256,
            "device": device["name"], "host": "Windows WASAPI", "block_ms": block_ms,
            "rvc_revision": UPSTREAM_REVISION}


class CalibrationStore:
    def __init__(self, root):
        self.path = root / "data" / "calibration.json"

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["version"] == _VERSION and isinstance(data["profiles"], dict):
                return data["profiles"]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("Could not read calibration profiles", exc_info=True)
        return {}

    @staticmethod
    def _id(key):
        return hashlib.sha256(json.dumps(key, sort_keys=True).encode("utf-8")).hexdigest()

    @staticmethod
    def _config(data, key):
        if not isinstance(data, dict):
            return None
        pitch, index_rate = data.get("pitch"), data.get("index_rate")
        formant, context = data.get("formant"), data.get("context_ms")
        if (type(pitch) is not int or not -24 <= pitch <= 24 or
                type(index_rate) not in (float, int) or not 0 <= index_rate <= 1 or
                (index_rate and not key["index_sha256"]) or
                type(formant) not in (float, int) or not -2 <= formant <= 2 or
                type(context) is not int or not 100 <= context <= 5000 or context % 10):
            return None
        from .calibration import CalibrationConfig

        return CalibrationConfig(pitch=pitch, index_rate=float(index_rate), formant=float(formant),
                                 context_ms=context)

    def _entry(self, profiles, key):
        entry = profiles.get(self._id(key), {})
        return entry if isinstance(entry, dict) and entry.get("identity") == key else {"identity": key}

    def confirmed(self, key):
        entry = self._entry(self._read(), key)
        return self._config(entry.get("confirmed"), key)

    def excluded(self, key):
        excluded = self._entry(self._read(), key).get("excluded", [])
        if not isinstance(excluded, list):
            return ()
        return tuple(config for row in excluded if (config := self._config(row, key)) is not None)

    def store_choice(self, key, config, *, accept):
        profiles = self._read()
        entry = self._entry(profiles, key)
        excluded = entry.get("excluded")
        if not isinstance(excluded, list):
            excluded = []
        if accept:
            chosen = asdict(config)
            entry["confirmed"] = chosen
            entry["confirmed_at"] = datetime.now(timezone.utc).isoformat()
            entry["excluded"] = [item for item in excluded if item != chosen]
        else:
            for candidate in config:
                row = asdict(candidate)
                if row not in excluded:
                    excluded.append(row)
            entry["excluded"] = excluded
        profiles[self._id(key)] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile("w", dir=self.path.parent, prefix="calibration-", suffix=".part",
                                    encoding="utf-8", delete=False) as stream:
                temporary = stream.name
                json.dump({"version": _VERSION, "profiles": profiles}, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            os.replace(temporary, self.path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
