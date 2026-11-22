"""Audio references shared by file and microphone voice conversion."""

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4


DEFAULT_VOICE = "ssb0009"
VOICE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    description: str
    source: str
    license: str
    reference: Path
    speaker: Path | None

    def public(self):
        return {"id": self.id, "name": self.name, "description": self.description,
                "source": self.source, "license": self.license, "file": True, "live": self.speaker is not None}


def _read_voice(directory: Path) -> Voice:
    manifest = directory / "voice.json"
    reference = directory / "reference.wav"
    speaker = directory / "speaker.npy"
    for path in (directory, manifest, reference, speaker):
        if path.resolve() != path:
            raise ValueError("音色必须使用软件目录中的本地文件")
    if not reference.is_file():
        raise ValueError("音色缺少参考录音")
    with manifest.open(encoding="utf-8-sig") as stream:
        data = json.loads(stream.read(32_769))
    if not isinstance(data, dict) or data.get("id") != directory.name:
        raise ValueError("音色编号无效")
    values = [data.get(key) for key in ("name", "description", "source", "license")]
    if any(not isinstance(value, str) or not value.strip() or len(value) > 512 for value in values):
        raise ValueError("音色信息无效")
    return Voice(directory.name, *(value.strip() for value in values), reference, speaker if speaker.is_file() else None)


def voice_catalog(root: Path) -> dict[str, Voice]:
    root = root.resolve()
    catalog = {}
    for library in (root / "models/voices", root / "data/voices"):
        if not library.is_dir() or library.resolve() != library:
            continue
        for directory in sorted(library.iterdir()):
            if not directory.is_dir() or not VOICE_ID.fullmatch(directory.name):
                continue
            try:
                catalog.setdefault(directory.name, _read_voice(directory))
            except (OSError, ValueError, RuntimeError) as error:
                log.warning("Skipped voice %s: %s", directory.name, error)

    references = root / ".work/voice-reference-probe"
    features = root / ".work/meanvc2-probe/embeddings"
    for voice_id, name in (("ssb0009", "普通话女声 · 01"), ("ssb1711", "普通话女声 · 02")):
        reference = references / f"{voice_id.upper()}-15s.wav"
        speaker = features / f"{voice_id.upper()}-15s.npy"
        if reference.is_file():
            catalog.setdefault(voice_id, Voice(voice_id, name, "普通话女声", "AISHELL-3", "Apache-2.0",
                                               reference, speaker if speaker.is_file() else None))
    return catalog


def install_reference(root: Path, source: Path, cancel, prepare_speaker=None) -> str | None:
    import numpy as np
    import soundfile as sf

    from voxsolo.backend.session.file_conversion import read_source_audio

    audio = read_source_audio(source, 22_050, cancel)
    if audio is None:
        return None
    if not 3 <= audio.duration_seconds <= 25 or float(np.max(np.abs(audio.pcm))) < 0.001:
        raise ValueError("请选择一段 3 到 25 秒的清晰人声录音。")

    root = root.resolve()
    library = root / "data/voices"
    library.mkdir(parents=True, exist_ok=True)
    if library.resolve() != library:
        raise ValueError("音色目录必须位于软件数据目录中。")
    voice_id = "voice-" + uuid4().hex
    with TemporaryDirectory(dir=library, prefix=".import-") as temporary:
        staged = Path(temporary) / voice_id
        staged.mkdir()
        reference = staged / "reference.wav"
        sf.write(reference, audio.pcm, audio.sample_rate, subtype="PCM_16")
        if prepare_speaker is not None and not cancel.is_set():
            prepare_speaker(reference, staged / "speaker.npy")
        metadata = {"id": voice_id, "name": source.stem.strip()[:96] or "导入音色", "description": "参考录音",
                    "source": "本机导入", "license": "由导入者提供授权"}
        (staged / "voice.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        if cancel.is_set():
            return None
        staged.rename(library / voice_id)
    return voice_id
