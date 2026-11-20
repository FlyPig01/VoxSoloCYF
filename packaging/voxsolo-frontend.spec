# -*- mode: python ; coding: utf-8 -*-
"""Small Qt host; the application's editable QML is staged separately as ui/."""
import os
from pathlib import Path

repo = Path(SPECPATH).resolve().parent
source_root = Path(os.environ.get("VOXSOLO_SOURCE_ROOT", str(repo))).resolve()
build_info = os.environ.get("VOXSOLO_BUILD_INFO_FILE")
version_file = os.environ.get("VOXSOLO_VERSION_FILE")
a = Analysis(
    [str(source_root / "src/voxsolo/frontend/main.py")],
    pathex=[str(source_root / "src")],
    binaries=[],
    datas=[(build_info, ".")] if build_info else [],
    hiddenimports=[
        "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickControls2",
    ],
    hookspath=[str(source_root / "packaging/hooks")],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "voxsolo.backend", "torch", "torchaudio", "transformers", "faiss",
        "librosa", "sounddevice", "soundfile", "numpy", "scipy", "numba",
        "PyQt6", "PyQt5", "PySide2", "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineQuick", "PySide6.QtWebEngineWidgets",
        "gradio", "FreeSimpleGUI", "tkinter",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="VoxSoloCYF",
    console=False,
    contents_directory="ui-runtime",
    upx=False,
    icon=str(source_root / "ui/assets/app-icon.ico"),
    version=version_file,
)
coll = COLLECT(exe, a.binaries, a.datas, name="frontend", upx=False)
