# -*- mode: python ; coding: utf-8 -*-
"""Independent inference/audio process; deliberately contains no Qt UI."""
import os
import json
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

repo = Path(SPECPATH).resolve().parent
source_root = Path(os.environ.get("VOXSOLO_SOURCE_ROOT", str(repo))).resolve()
asset_lock = json.loads((source_root / "locks/voice-models.json").read_text(encoding="utf-8"))
repo_root = Path(os.environ.get("VOXSOLO_REPO_ROOT", str(repo))).resolve()
seed = repo_root / ".work/seed-vc-probe/upstream"
mean = repo_root / ".work/meanvc2-probe" / ("MeanVC2-" + asset_lock["upstream"]["meanvc2"]) / "runtime"
datas = [
    (str(seed / relative), str(Path("seed-vc") / Path(relative).parent))
    for relative in (
        "configs/v2/vc_wrapper.yaml",
        "configs/presets/config_dit_mel_seed_uvit_xlsr_tiny.yml",
        "configs/hifigan.yml",
    )
]
for root, folder, sources in (
    (seed, "seed-vc", [seed / "hf_utils.py", *(seed / "modules").rglob("*.py")]),
    (mean, "meanvc2", [mean / "run_rt.py", *(mean / "src").rglob("*.py")]),
):
    for source in sources:
        datas.append((str(source), str(Path(folder) / source.relative_to(root).parent)))
build_info = os.environ.get("VOXSOLO_BUILD_INFO_FILE")
version_file = os.environ.get("VOXSOLO_VERSION_FILE")
if build_info:
    datas.append((build_info, "."))
binaries = []
hiddenimports = [
    "voxsolo.backend.engines.seed_vc", "voxsolo.backend.engines.meanvc2",
    "voxsolo.backend.secure_pipe", "safetensors.torch",
    "modules.audio", "modules.v2.cfm", "modules.v2.dit_wrapper",
    "modules.v2.length_regulator", "modules.v2.vc_wrapper", "modules.campplus.DTDNN",
    "modules.astral_quantization.default_model", "modules.astral_quantization.convnext",
    "modules.astral_quantization.bsq", "modules.bigvgan.bigvgan",
    "modules.commons", "modules.flow_matching", "modules.hifigan.generator", "modules.hifigan.f0_predictor",
    "torchaudio.compliance.kaldi", "torchaudio.transforms", "x_transformers.x_transformers",
]

for package in ("librosa", "soundfile", "sounddevice", "hydra", "omegaconf"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports

for package in ("transformers", "huggingface_hub", "tokenizers", "safetensors"):
    datas += collect_data_files(package)
for package in (
    "transformers.models.auto", "transformers.models.hubert",
    "transformers.models.wav2vec2", "transformers.models.whisper", "transformers.generation",
):
    hiddenimports += collect_submodules(package)
for distribution in (
    "transformers", "huggingface-hub", "tokenizers", "safetensors", "torch",
    "torchaudio", "filelock", "numpy", "packaging", "PyYAML", "regex", "requests", "tqdm",
    "hydra-core", "omegaconf", "antlr4-python3-runtime", "einops", "x-transformers",
):
    datas += copy_metadata(distribution)

a = Analysis(
    [str(source_root / "src/voxsolo/backend/main.py")],
    pathex=[str(source_root / "src"), str(seed)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # x-transformers scripts softclamp at import time. TorchScript reads its .py source.
    module_collection_mode={"x_transformers": "pyz+py"},
    excludes=[
        "voxsolo.frontend", "PySide6", "PyQt6", "PyQt5", "PySide2",
        "gradio", "FreeSimpleGUI", "tkinter", "faiss", "sherpa_onnx",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="VoxSoloWorker",
    console=False,
    contents_directory="runtime",
    upx=False,
    icon=str(source_root / "ui/assets/app-icon.ico"),
    version=version_file,
)
def inference_payload(entries):
    legacy_paths = ("faiss", "sherpa_onnx", "torchfcpe")
    return [entry for entry in entries if not entry[0].casefold().startswith(legacy_paths)]


coll = COLLECT(exe, inference_payload(a.binaries), inference_payload(a.datas), name="worker", upx=False)
