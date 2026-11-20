"""Filesystem layout for development and portable builds."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelFiles:
    base: Path
    voice: Path
    index: Path


def model_files(root: Path) -> ModelFiles:
    packaged = root / "models"
    if packaged.is_dir():
        voice = packaged / "voices" / "p231"
        return ModelFiles(packaged / "base", voice / "voice.pth", voice / "voice.index")
    stage = root / ".work" / "phase1" / "rvc" / "assets"
    return ModelFiles(
        stage,
        stage / "weights" / "Fp231rmvpe.pth",
        stage / "indices" / "added_IVF1216_Flat_nprobe_1_Fp231rmvpe_v2.index",
    )
