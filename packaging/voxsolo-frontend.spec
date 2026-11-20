# -*- mode: python ; coding: utf-8 -*-
"""Small Qt host; the application's editable QML is staged separately as ui/."""
from pathlib import Path

repo = Path(SPECPATH).resolve().parent
a = Analysis(
    [str(repo / "src/voxsolo/frontend/main.py")],
    pathex=[str(repo / "src")],
    binaries=[],
    datas=[],
    hiddenimports=[
        "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickControls2",
    ],
    hookspath=[],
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
)
coll = COLLECT(exe, a.binaries, a.datas, name="frontend", upx=False)
