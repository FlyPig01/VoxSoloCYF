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
installed_runtime = repo_root / "dist/VoxSoloCYF/worker/runtime"
seed = repo_root / ".work/seed-vc-probe/upstream"
mean = repo_root / ".work/meanvc2-probe" / ("MeanVC2-" + asset_lock["upstream"]["meanvc2"]) / "runtime"
if not (seed / "modules/flow_matching.py").is_file():
    seed = installed_runtime / "seed-vc"
if not (mean / "run_rt.py").is_file():
    mean = installed_runtime / "meanvc2"
datas = [
    (str(seed / relative), str(Path("seed-vc") / Path(relative).parent))
    for relative in (
        "configs/presets/config_dit_mel_seed_uvit_xlsr_tiny.yml",
        "configs/hifigan.yml",
    )
]
seed_modules = seed / "modules"
seed_sources = [seed_modules / f"{module}.py" for module in (
    "audio", "commons", "diffusion_transformer", "encodec", "flow_matching", "rmvpe", "wavenet",
)]
for module in ("bigvgan", "campplus", "hifigan"):
    seed_sources.extend((seed_modules / module).rglob("*.py"))
for root, folder, sources in (
    (seed, "seed-vc", seed_sources),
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
    "modules.audio", "modules.bigvgan.bigvgan", "modules.campplus.DTDNN", "modules.rmvpe",
    "modules.commons", "modules.flow_matching", "modules.hifigan.generator", "modules.hifigan.f0_predictor",
    "torchaudio.compliance.kaldi", "torchaudio.transforms", "x_transformers.x_transformers",
    "s3prl.upstream.wavlm.WavLM", "s3prl.upstream.wavlm.expert", "s3prl.upstream.interfaces",
]
datas += collect_data_files("s3prl", includes=["version.txt"])

for package in ("librosa", "soundfile", "sounddevice"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports

for package in ("transformers", "huggingface_hub", "tokenizers", "safetensors"):
    datas += collect_data_files(package)
for package in (
    "transformers.models.auto",
    "transformers.models.wav2vec2", "transformers.models.whisper", "transformers.generation",
):
    hiddenimports += collect_submodules(package)
for distribution in (
    "transformers", "huggingface-hub", "tokenizers", "safetensors", "torch",
    "torchaudio", "filelock", "numpy", "packaging", "PyYAML", "regex", "requests", "tqdm",
    "einops", "x-transformers", "s3prl",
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
