# -*- mode: python ; coding: utf-8 -*-
"""Independent inference/audio process; deliberately contains no Qt UI."""
import os
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

repo = Path(SPECPATH).resolve().parent
source_root = Path(os.environ.get("VOXSOLO_SOURCE_ROOT", str(repo))).resolve()
upstream = Path(os.environ.get("VOXSOLO_UPSTREAM_ROOT", str(repo / ".work/phase1/rvc"))).resolve()
datas = [(str(upstream / "i18n/locale"), "i18n/locale")]
build_info = os.environ.get("VOXSOLO_BUILD_INFO_FILE")
version_file = os.environ.get("VOXSOLO_VERSION_FILE")
if build_info:
    datas.append((build_info, "."))
binaries = []
hiddenimports = [
    "voxsolo.backend.engines.rvc", "voxsolo.backend.secure_pipe", "infer.rtrvc", "infer.hubert", "infer.rmvpe",
    "infer.module.models", "i18n.i18n", "configs.config",
    "tools.cuda_graph", "tools.file_io", "safetensors.torch",
]

if find_spec("sherpa_onnx"):
    binaries += collect_dynamic_libs("sherpa_onnx")
    hiddenimports.append("sherpa_onnx.lib._sherpa_onnx")

for package in ("librosa", "faiss", "soundfile", "sounddevice"):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports

for package in ("transformers", "huggingface_hub", "tokenizers", "safetensors"):
    datas += collect_data_files(package)
for package in (
    "transformers.models.auto", "transformers.models.hubert",
    "transformers.models.wav2vec2", "transformers.generation",
):
    hiddenimports += collect_submodules(package)
for distribution in (
    "transformers", "huggingface-hub", "tokenizers", "safetensors", "torch",
    "torchaudio", "filelock", "numpy", "packaging", "PyYAML", "regex", "requests", "tqdm",
):
    datas += copy_metadata(distribution)

a = Analysis(
    [str(source_root / "src/voxsolo/backend/main.py")],
    pathex=[str(source_root / "src"), str(upstream)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "voxsolo.frontend", "PySide6", "PyQt6", "PyQt5", "PySide2",
        "gradio", "FreeSimpleGUI", "tkinter", "torchfcpe", "infer.fcpe",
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
coll = COLLECT(exe, a.binaries, a.datas, name="worker", upx=False)
