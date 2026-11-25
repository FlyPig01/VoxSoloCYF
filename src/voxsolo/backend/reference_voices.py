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
_BUILTIN_VOICES = {DEFAULT_VOICE: "普通话女声 · 01", "ssb1711": "普通话女声 · 02"}
_MANIFEST_LIMIT = 32_769
_IMPORT_NAME = re.compile(r"^我的录音 (\d{1,3})$")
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
    imported: bool = False

    def public(self):
        return {"id": self.id, "name": self.name, "description": self.description,
                "source": self.source, "license": self.license, "file": True, "live": self.speaker is not None,
                "imported": self.imported}


def _read_metadata(manifest: Path) -> dict:
    with manifest.open(encoding="utf-8-sig") as stream:
        data = json.loads(stream.read(_MANIFEST_LIMIT))
    if not isinstance(data, dict) or data.get("id") != manifest.parent.name:
        raise ValueError("音色编号无效")
    return data


def _read_voice(directory: Path, *, imported: bool) -> Voice:
    manifest = directory / "voice.json"
    reference = directory / "reference.wav"
    speaker = directory / "speaker.npy"
    for path in (directory, manifest, reference, speaker):
        if path.resolve() != path:
            raise ValueError("音色必须使用软件目录中的本地文件")
    if not reference.is_file():
        raise ValueError("音色缺少参考录音")
    data = _read_metadata(manifest)
    values = [data.get(key) for key in ("name", "description", "source", "license")]
    if any(not isinstance(value, str) or not value.strip() or len(value) > 512 for value in values):
        raise ValueError("音色信息无效")
    return Voice(directory.name, *(value.strip() for value in values), reference,
                 speaker if speaker.is_file() else None, imported)


def voice_catalog(root: Path) -> dict[str, Voice]:
    root = root.resolve()
    catalog = {}
    user_library = root / "data/voices"
    for library in (root / "models/voices", user_library):
        if not library.is_dir() or library.resolve() != library:
            continue
        for directory in sorted(library.iterdir()):
            if not directory.is_dir() or not VOICE_ID.fullmatch(directory.name):
                continue
            try:
                imported = library == user_library and directory.name not in _BUILTIN_VOICES
                catalog.setdefault(directory.name, _read_voice(directory, imported=imported))
            except (OSError, ValueError, RuntimeError) as error:
                log.warning("Skipped voice %s: %s", directory.name, error)

    references = root / ".work/voice-reference-probe"
    features = root / ".work/meanvc2-probe/embeddings"
    for voice_id, name in _BUILTIN_VOICES.items():
        reference = references / f"{voice_id.upper()}-15s.wav"
        speaker = features / f"{voice_id.upper()}-15s.npy"
        if reference.is_file():
            catalog.setdefault(voice_id, Voice(voice_id, name, "普通话女声", "AISHELL-3", "Apache-2.0",
                                               reference, speaker if speaker.is_file() else None))
    return catalog


def _imported_directory(root: Path, voice_id: str) -> Path:
    if not isinstance(voice_id, str) or not VOICE_ID.fullmatch(voice_id):
        raise ValueError("音色编号无效。")
    voice = voice_catalog(root).get(voice_id)
    if voice is None or not voice.imported:
        raise ValueError("只能管理本机导入的音色。")
    return voice.reference.parent


def rename_reference(root: Path, voice_id: str, name: str) -> None:
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 96:
        raise ValueError("请输入 1 到 96 个字符的音色名称。")
    manifest = _imported_directory(root, voice_id) / "voice.json"
    metadata = _read_metadata(manifest)
    metadata["name"] = name.strip()
    contents = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
    if len(contents) > _MANIFEST_LIMIT:
        raise ValueError("音色信息超过大小限制。")
    with TemporaryDirectory(dir=manifest.parent, prefix=".rename-") as temporary:
        staged = Path(temporary) / manifest.name
        staged.write_text(contents, encoding="utf-8")
        staged.replace(manifest)


def delete_reference(root: Path, voice_id: str) -> None:
    directory = _imported_directory(root, voice_id)
    # Remove the voice from the catalog in one move before deleting its individual files.
    with TemporaryDirectory(dir=directory.parent, prefix=".delete-", ignore_cleanup_errors=True) as temporary:
        staged = Path(temporary) / directory.name
        directory.rename(staged)
    if staged.exists():
        log.warning("Could not clean up deleted voice directory %s", staged)


def _next_import_name(root: Path) -> str:
    used = set()
    for voice in voice_catalog(root).values():
        if not voice.imported:
            continue
        match = _IMPORT_NAME.fullmatch(voice.name)
        if match:
            used.add(int(match.group(1)))
    number = 1
    while number in used:
        number += 1
    return f"我的录音 {number:02d}"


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
        metadata = {"id": voice_id, "name": _next_import_name(root), "description": "参考录音",
                    "source": "本机导入", "license": "由导入者提供授权"}
        (staged / "voice.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        if cancel.is_set():
            return None
        staged.rename(library / voice_id)
    return voice_id
