"""Filesystem layout for development and portable builds."""

from dataclasses import dataclass
from pathlib import Path
import sys


@dataclass(frozen=True)
class ModelFiles:
    base: Path
    voice: Path
    index: Path | None


def packaged_model_root(root: Path) -> Path:
    direct = root / "models"
    if direct.is_dir() or getattr(sys, "frozen", False):
        return direct
    return root / "dist" / "VoxSoloCYF" / "models"


def model_files(root: Path) -> ModelFiles:
    packaged = packaged_model_root(root)
    if packaged.is_dir() or getattr(sys, "frozen", False):
        voice = packaged / "voices" / "p231"
        return ModelFiles(packaged / "base", voice / "voice.pth", voice / "voice.index")
    stage = root / ".work" / "phase1" / "rvc" / "assets"
    return ModelFiles(
        stage,
        stage / "weights" / "Fp231rmvpe.pth",
        stage / "indices" / "added_IVF1216_Flat_nprobe_1_Fp231rmvpe_v2.index",
    )
