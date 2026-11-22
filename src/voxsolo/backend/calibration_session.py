"""In-memory calibration audio and persistence for explicitly selected settings."""

from dataclasses import asdict, dataclass, field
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
_MIN_RECORD_SECONDS = 10
_MIN_VOICE_SECONDS = 6.3
PROMPTS = (
    {"id": "tuning_normal", "seconds": 15,
     "text": "我今天下班以后去了一趟超市，买了两瓶水和一袋水果。回家路上风有一点大，我就把外套拉链拉上了。"},
    {"id": "tuning_quick", "seconds": 15,
     "text": "我差一点忘了带钥匙，赶紧上楼拿了回来。你到楼下以后等我一下，我们拿好东西就一起出门。"},
    {"id": "tuning_varied", "seconds": 15,
     "text": "这杯茶先放桌上，别碰到旁边的电脑。你刚才说要早点走吗？没关系，我去门口等一会儿。"},
    {"id": "holdout", "seconds": 15,
     "text": "雨要是下大了，我们是不是可以晚一点再出发？前面那家店也还开着，要不要进去坐一会儿？其实都可以。"},
)


class InsufficientSpeech(ValueError):
    def __init__(self, prompt_id):
        super().__init__("没有录到足够语音，请按提示读完。")
        self.prompt_id = prompt_id


@dataclass
class MicrophoneCalibration:
    voice: object
    block_ms: int
    pitch: int
    index_rate: float
    clips: tuple[tuple, tuple]
    excluded: set = field(default_factory=set)


def capture_clips(audio, device, cancel, prompt, progress=None):
    from .calibration import CalibrationClip, _pitch
    from .session.buffer import PcmBuffer
    import numpy as np

    ring = PcmBuffer(2 * _RATE)
    overflows = 0

    def consume(data, overflow):
        nonlocal overflows
        overflows += int(overflow)
        ring.write(data)

    clips = []
    with audio.capture(device, consume) as stream:
        for index, item in enumerate(PROMPTS, 1):
            for attempt in range(2):
                if cancel.is_set():
                    return None
                pending = ring.available
                if pending:
                    ring.read_into(np.empty(pending, dtype=np.float32))
                prompt({**item, "index": index, "total": len(PROMPTS), "retry": bool(attempt),
                        "minimum_voice_seconds": _MIN_VOICE_SECONDS})
                pcm, voiced = _record_prompt(stream, ring, item, cancel, progress, _pitch)
                if pcm is None:
                    return None
                if voiced >= _MIN_VOICE_SECONDS:
                    clips.append(CalibrationClip(pcm, item["text"]))
                    break
            else:
                raise InsufficientSpeech(item["id"])
    if overflows or ring.dropped:
        raise RuntimeError("校准录音有断音，请重新录制")
    return tuple(clips[:-1]), (clips[-1],)


def _record_prompt(stream, ring, item, cancel, progress, pitch):
    import numpy as np

    pcm = np.empty(item["seconds"] * _RATE, dtype=np.float32)
    written = checked = 0
    voiced = 0.0
    last_voice = 0.0
    deadline = monotonic() + item["seconds"] + 3
    while written < len(pcm):
        if cancel.is_set():
            return None, 0.0
        if not stream.active or monotonic() >= deadline:
            raise RuntimeError("校准录音中断，请检查麦克风后重试")
        written += ring.read_into(pcm[written:])
        if written - checked >= _RATE or written == len(pcm):
            chunk = pcm[checked:written]
            if (len(chunk) >= _RATE // 5 and np.isfinite(chunk).all()
                    and np.max(np.abs(chunk)) >= 0.001):
                voiced_frames = np.flatnonzero(pitch(chunk))
                if len(voiced_frames):
                    voiced += len(voiced_frames) / 100
                    last_voice = checked / _RATE + voiced_frames[-1] / 100
            checked = written
            elapsed = written / _RATE
            if progress is not None:
                progress({"id": item["id"], "voiced_seconds": round(voiced, 2),
                          "target_seconds": _MIN_VOICE_SECONDS, "elapsed_seconds": elapsed})
            if elapsed >= _MIN_RECORD_SECONDS and voiced >= _MIN_VOICE_SECONDS and elapsed - last_voice >= 0.65:
                break
        if written < len(pcm):
            cancel.wait(0.01)
    return pcm[:written], voiced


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

        config = CalibrationConfig(pitch=pitch, index_rate=float(index_rate), formant=float(formant),
                                   context_ms=context)
        if data.get("mapping") is None:
            return config
        from dataclasses import replace
        from .engines.pitch import DriftSettings, PitchMapping

        try:
            fingerprint = data["target_fingerprint"]
            if not isinstance(fingerprint, str) or len(fingerprint) != 64:
                return config
            mapping = PitchMapping(**data["mapping"])
            drift = DriftSettings(**data["drift"]) if data.get("drift") is not None else None
        except (KeyError, TypeError, ValueError):
            return config
        return replace(config, mapping=mapping, drift=drift, target_fingerprint=fingerprint)

    def _entry(self, profiles, key):
        entry = profiles.get(self._id(key), {})
        return entry if isinstance(entry, dict) and entry.get("identity") == key else {"identity": key}

    def confirmed(self, key):
        entry = self._entry(self._read(), key)
        return self._config(entry.get("confirmed"), key)

    def store_choice(self, key, config):
        profiles = self._read()
        entry = self._entry(profiles, key)
        entry["confirmed"] = asdict(config)
        entry["confirmed_at"] = datetime.now(timezone.utc).isoformat()
        entry.pop("excluded", None)
        profiles[self._id(key)] = entry
        self._write(profiles)

    def restore_recommended(self, key):
        profiles = self._read()
        entry = self._entry(profiles, key)
        if self._config(entry.get("confirmed"), key) is None:
            return False
        profiles.pop(self._id(key), None)
        self._write(profiles)
        return True

    def _write(self, profiles):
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
