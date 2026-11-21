"""Local catalog of installed RVC voices and their inference presets."""

from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re

from .paths import ModelFiles, model_files, packaged_model_root

log = logging.getLogger(__name__)
DEFAULT_VOICE = "p231"
P231_MODEL_SHA256 = "12f819e129c6e48779439e491b85593b8819d094f751c3515ea13be6bd8b5a59"
P231_INDEX_SHA256 = "14c3a6fb421ed0c77654bb9ed5778307ff0204d7b047b6bbe37922af42f601ab"
_VOICE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    description: str
    source: str
    license: str
    files: ModelFiles
    model_sha256: str
    index_sha256: str | None
    index_rate: float

    def public(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name, "description": self.description,
                "source": self.source, "license": self.license}


def _local_file(file: Path) -> bool:
    return file.is_file() and file.resolve() == file


def _read_voice(directory: Path, models: Path) -> Voice:
    manifest = directory / "voice.json"
    if not _local_file(manifest):
        raise ValueError("missing local voice.json")
    with manifest.open(encoding="utf-8-sig") as stream:
        metadata = json.loads(stream.read(32769))
    if not isinstance(metadata, dict) or metadata.get("id") != directory.name:
        raise ValueError("manifest voice ID must match the directory")
    fields = [metadata.get(key) for key in ("name", "description", "source", "license")]
    if any(not isinstance(value, str) or not value.strip() or len(value) > 512 for value in fields):
        raise ValueError("invalid voice metadata")

    model, index = directory / "voice.pth", directory / "voice.index"
    model_hash, index_hash = metadata.get("model_sha256"), metadata.get("index_sha256")
    if not isinstance(model_hash, str) or not _SHA256.fullmatch(model_hash) or not _local_file(model):
        raise ValueError("missing local model or its SHA-256")
    if index_hash is not None and (not isinstance(index_hash, str) or not _SHA256.fullmatch(index_hash)
                                   or not _local_file(index)):
        raise ValueError("invalid local index or its SHA-256")
    rate = metadata.get("index_rate", 0)
    if type(rate) not in (int, float) or not 0 <= rate <= 1 or (rate > 0 and index_hash is None):
        raise ValueError("invalid index ratio")
    return Voice(directory.name, *(value.strip() for value in fields),
                 ModelFiles(models / "base", model, index if index_hash else None),
                 model_hash, index_hash, float(rate))


def voice_catalog(root: Path) -> dict[str, Voice]:
    root = root.resolve()
    catalog = {}
    baseline = model_files(root)
    if baseline.index is not None and _local_file(baseline.voice) and _local_file(baseline.index):
        catalog[DEFAULT_VOICE] = Voice(DEFAULT_VOICE, "VCTK p231", "女声 · RVC v2",
                                       "Nekochu / VCTK", "Apache-2.0", baseline,
                                       P231_MODEL_SHA256, P231_INDEX_SHA256, 0.3)

    models = packaged_model_root(root)
    directory = models / "voices"
    if not directory.is_dir() or directory.resolve() != directory:
        return catalog
    for entry in sorted(directory.iterdir()):
        if entry.name == DEFAULT_VOICE or not _VOICE_ID.fullmatch(entry.name) or not entry.is_dir():
            continue
        try:
            catalog[entry.name] = _read_voice(entry, models)
        except (OSError, ValueError, RecursionError) as error:
            log.warning("Skipped installed voice %s: %s", entry.name, error)
    return catalog
