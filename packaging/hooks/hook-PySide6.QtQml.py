"""Collect the QML imports used by VoxSoloCYF, without unrelated Qt products.

The default hook walks every installed QML module and thereby collects WebEngine,
3D, multimedia and charts even when no application code imports them. Keep the
normal Qt dependency handling but enumerate the Basic-style import closure.
This hook is intentionally version-locked with the build environment and must
be revised if the application adds another Qt QML import or control style.
"""
from pathlib import Path, PurePosixPath

from PyInstaller.utils.hooks.qt import add_qt6_dependencies, pyside6_library_info

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
imports = (
    "QtQml", "QtQml/Models", "QtQml/WorkerScript",
    "QtQuick", "QtQuick/Window", "QtQuick/Layouts", "QtQuick/Templates",
    "QtQuick/Controls", "QtQuick/Controls/impl",
    "QtQuick/Controls/Basic", "QtQuick/Controls/Basic/impl", "QtQuick/Shapes",
    "QtQuick/Dialogs", "QtQuick/Dialogs/quickimpl",
)
qml_root = Path(pyside6_library_info.location["QmlImportsPath"])
destination = PurePosixPath(pyside6_library_info.qt_rel_dir) / "qml"
for module in imports:
    qmldir = qml_root / module / "qmldir"
    if not qmldir.is_file():
        raise RuntimeError(f"Required VoxSoloCYF QML import is absent: {qmldir}")
    plugin_binaries, plugin_datas = pyside6_library_info._process_qml_plugin(qmldir)
    for source in plugin_binaries:
        binaries.append((str(source), str(destination / source.relative_to(qml_root).parent)))
    for source in plugin_datas:
        relative = source.relative_to(qml_root)
        datas.append((str(source), str(destination / (relative if source.is_dir() else relative.parent))))
