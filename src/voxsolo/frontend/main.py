"""Launch VoxSolo's Qt Quick UI; --preview-ui never starts the audio worker."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--preview-ui", action="store_true")
    parser.add_argument("--smoke-ui", action="store_true", help="Load QML without the worker, then exit with its status")
    parser.add_argument("--screenshot", type=Path, help="Save a window PNG; --smoke-ui exits after capture")
    args = parser.parse_args()
    root = (args.root or (Path(sys.executable).parent if getattr(sys, "frozen", False)
                          else Path(__file__).resolve().parents[3])).resolve()
    cache = root / "data" / "cache"
    for variable, suffix in (("QML_DISK_CACHE_PATH", "qml"), ("QT_SHADER_CACHE_PATH", "shaders"),
                             ("TEMP", "tmp"), ("TMP", "tmp")):
        target = cache / suffix
        target.mkdir(parents=True, exist_ok=True)
        os.environ[variable] = str(target)
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")

    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QFont
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickWindow
    from PySide6.QtWidgets import QApplication
    from voxsolo.frontend.bridge import StudioBridge

    application = QApplication([sys.argv[0]])
    application.setApplicationName("VoxSoloCYF")
    application.setOrganizationName("VoxSoloCYF")
    application.setFont(QFont("Microsoft YaHei UI", 10))
    bridge = StudioBridge(root, preview=args.preview_ui or args.smoke_ui)
    application.aboutToQuit.connect(bridge.shutdown)
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("studio", bridge)
    engine.addImportPath(str(root / "ui"))
    engine.load(QUrl.fromLocalFile(str(root / "ui" / "Main.qml")))
    if not engine.rootObjects():
        if sys.stderr is not None:
            print("QML load failed: " + str(root / "ui" / "Main.qml"), file=sys.stderr)
        return 2

    def capture_or_exit() -> None:
        if args.screenshot:
            target = args.screenshot.resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            window = engine.rootObjects()[0]
            if not window.grabWindow().save(str(target)):
                if sys.stderr is not None:
                    print("Screenshot failed: " + str(target), file=sys.stderr)
                application.exit(3)
                return
            if sys.stdout is not None:
                print("Screenshot: " + str(target), flush=True)
        if args.smoke_ui:
            if sys.stdout is not None:
                print("QML loaded successfully", flush=True)
            application.quit()

    if args.smoke_ui or args.screenshot:
        QTimer.singleShot(850, capture_or_exit)
    if not args.preview_ui and not args.smoke_ui:
        QTimer.singleShot(200, bridge.launch)
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
