"""Launch VoxSolo's Qt Quick UI; --preview-ui never starts the audio worker."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import sys
from time import monotonic


def main() -> int:
    started = monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--preview-ui", action="store_true")
    parser.add_argument("--smoke-ui", action="store_true", help="Load QML without the worker, then exit with its status")
    parser.add_argument("--release-check", action="store_true", help="Verify the window, worker version and device enumeration")
    parser.add_argument("--request-quit", action="store_true", help="Close the desktop instance in this app directory")
    parser.add_argument("--screenshot", type=Path, help="Save a window PNG; --smoke-ui exits after capture")
    args = parser.parse_args()
    root = (args.root or (Path(sys.executable).parent if getattr(sys, "frozen", False)
                          else Path(__file__).resolve().parents[3])).resolve()
    if args.request_quit:
        from PySide6.QtCore import QCoreApplication
        from voxsolo.frontend.windows import LocalInstance

        application = QCoreApplication([sys.argv[0]])
        if not (root / "data").is_dir():
            return 0
        instance = LocalInstance(root)
        result = instance.request_quit()
        application.quit()
        return 0 if result else 5
    inherited_temp = {name: os.environ.get(name, "") for name in ("TEMP", "TMP")}
    cache = root / "data" / "cache" / "gui"
    startup_error = None
    for variable, suffix in (("QML_DISK_CACHE_PATH", "qml"), ("QT_SHADER_CACHE_PATH", "shaders"),
                             ("TEMP", "tmp"), ("TMP", "tmp")):
        target = cache / suffix
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.environ[variable] = str(target)
        except OSError as error:
            startup_error = error
            break
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")

    from PySide6.QtCore import QPoint, Qt, QTimer, QUrl
    from PySide6.QtGui import QCursor, QFont, QFontDatabase, QIcon, QWindow
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickWindow
    from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon
    from voxsolo.frontend.bridge import StudioBridge
    from voxsolo.frontend.strings import tr
    from voxsolo.frontend.windows import LocalInstance

    application = QApplication([sys.argv[0]])
    QQuickWindow.setDefaultAlphaBuffer(True)
    application.setApplicationName("VoxSoloCYF")
    application.setOrganizationName("VoxSoloCYF")
    available_fonts = {family.casefold(): family for family in QFontDatabase.families()}
    font_family = next((available_fonts[name.casefold()] for name in (
        "Microsoft YaHei UI", "Microsoft YaHei", "DengXian", "SimHei", "SimSun"
    ) if name.casefold() in available_fonts), QFont().defaultFamily())
    QFont.insertSubstitution("Microsoft YaHei UI", font_family)
    QFont.insertSubstitution("Microsoft YaHei", font_family)
    application.setFont(QFont(font_family, 10))
    icon = QIcon(str(root / "ui" / "assets" / "app-icon.ico"))
    application.setWindowIcon(icon)
    if startup_error:
        if not args.release_check and not args.smoke_ui:
            QMessageBox.warning(None, "VoxSoloCYF", "软件目录无法写入。请将整个目录移到可写位置后重新打开。")
        return 4
    from logging.handlers import RotatingFileHandler

    try:
        log_directory = root / "data" / "logs"
        log_directory.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
            RotatingFileHandler(log_directory / "frontend.log", maxBytes=2 * 1024**2, backupCount=2, encoding="utf-8")])
    except OSError:
        if not args.release_check and not args.smoke_ui:
            QMessageBox.warning(None, "VoxSoloCYF", "无法写入软件日志目录。请将整个目录移到可写位置。")
        return 4
    log = logging.getLogger(__name__)
    instance = None
    if not args.preview_ui and not args.smoke_ui:
        instance = LocalInstance(root)
        try:
            if not instance.acquire():
                return 5 if args.release_check else 0
        except RuntimeError as error:
            log.exception("Single-instance activation failed")
            if not args.release_check:
                QMessageBox.warning(None, "VoxSoloCYF", f"无法启动软件窗口。{error}")
            return 5
    bridge = StudioBridge(root, preview=args.preview_ui or args.smoke_ui)
    bridge.inherited_temp = inherited_temp
    application.aboutToQuit.connect(bridge.shutdown)
    application.applicationStateChanged.connect(
        lambda state: bridge.refreshDevices() if state == Qt.ApplicationState.ApplicationActive else None
    )
    if instance is not None:
        application.aboutToQuit.connect(instance.close)
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("studio", bridge)
    engine.addImportPath(str(root / "ui"))

    def load_window(name):
        path = root / "ui" / name
        before = len(engine.rootObjects())
        engine.load(QUrl.fromLocalFile(str(path)))
        objects = engine.rootObjects()
        if len(objects) > before:
            return objects[-1]
        log.error("QML load failed: %s", path)
        if sys.stderr is not None:
            print("QML load failed: " + str(path), file=sys.stderr)
        return None

    window = load_window("Main.qml")
    if window is None:
        return 2
    engine.setInitialProperties({"appBridge": bridge})
    startup_window = load_window("StartupWindow.qml")
    if startup_window is None:
        return 2
    engine.setInitialProperties({})
    log.info("Window loaded in %.0f ms", (monotonic() - started) * 1000)

    handoff_timer = QTimer(application)
    handoff_timer.setSingleShot(True)
    first_frame_pending = False

    def dismiss_startup():
        handoff_timer.stop()
        startup_window.hide()

    handoff_timer.timeout.connect(dismiss_startup)

    def on_main_first_frame():
        nonlocal first_frame_pending
        if not first_frame_pending:
            return
        first_frame_pending = False
        window.frameSwapped.disconnect(on_main_first_frame)
        dismiss_startup()
        log.info("Main window rendered in %.0f ms", (monotonic() - started) * 1000)

    def show_ready_window():
        nonlocal first_frame_pending
        visibility = startup_window.visibility()
        if visibility == QWindow.Visibility.Hidden:
            return
        if visibility == QWindow.Visibility.Minimized:
            window.showMinimized()
            dismiss_startup()
            return
        window.frameSwapped.connect(on_main_first_frame, Qt.ConnectionType.QueuedConnection)
        first_frame_pending = True
        handoff_timer.start(1000)
        window.show()

    def show_window():
        target = window if bridge.startupReady else startup_window
        target.showNormal()
        target.raise_()
        target.requestActivate()

    def hide_window():
        if bridge.startupReady:
            window.hide()
        dismiss_startup()

    def disable_close_to_tray():
        window.setProperty("closeToTray", False)
        startup_window.setProperty("closeToTray", False)

    def exit_application():
        disable_close_to_tray()
        application.quit()

    if instance is not None:
        instance.activated.connect(show_window)
        instance.quitRequested.connect(exit_application)
    tray = None
    if not args.smoke_ui and not args.release_check and not args.preview_ui and QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon(icon, application)
        tray_menu = QMenu()
        tray_menu.addAction(tr("打开 VoxSoloCYF"), show_window)
        route = tray_menu.addAction(bridge.routeStatus)
        route.setEnabled(False)
        tray_menu.addSeparator()
        converted = tray_menu.addAction(tr("开始变声"), bridge.useConverted)
        stop = tray_menu.addAction(tr("停止输出"), bridge.stopOutput)
        converted.setEnabled(False)
        stop.setEnabled(False)
        tray_menu.addSeparator()
        tray_menu.addAction(tr("退出"), exit_application)
        tray.setContextMenu(tray_menu)

        def update_tray():
            status = bridge.routeStatus
            tray.setToolTip(f"VoxSoloCYF · {status}")
            route.setText(status)
            converted.setEnabled(bridge.startupReady and bridge.canUseConverted)
            stop.setEnabled(bridge.startupReady and bridge.canStop)

        bridge.changed.connect(update_tray)
        bridge.trayRequested.connect(hide_window)
        bridge.enable_tray()
        window.setProperty("closeToTray", True)
        startup_window.setProperty("closeToTray", True)
        application.commitDataRequest.connect(disable_close_to_tray)
        tray.activated.connect(lambda reason: show_window() if reason in (
            QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        tray.show()

    if args.release_check:
        def exit_when_checked():
            if bridge.state == "error":
                application.exit(7)
            elif bridge.startupReady and bridge.connected and bridge.state == "idle":
                window.create()
                if window.grabWindow().isNull():
                    log.error("Release check could not render the main window")
                    application.exit(3)
                    return
                log.info("Release check passed in %.0f ms", (monotonic() - started) * 1000)
                application.quit()

        bridge.changed.connect(exit_when_checked)
        QTimer.singleShot(55000, lambda: application.exit(8))
    else:
        bridge.startupReadyChanged.connect(show_ready_window)

    def capture_or_exit() -> None:
        if args.screenshot:
            target = args.screenshot.resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            visible_window = window if bridge.startupReady else startup_window
            if not visible_window.grabWindow().save(str(target)):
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
    if bridge.startupReady:
        window.show()
    elif not args.release_check:
        screen = application.screenAt(QCursor.pos()) or application.primaryScreen()
        if screen is not None:
            startup_window.setScreen(screen)
            center = screen.availableGeometry().center()
            startup_window.setPosition(center - QPoint(startup_window.width() // 2, startup_window.height() // 2))
        startup_window.show()
    if not bridge.startupReady:
        QTimer.singleShot(200, bridge.launch)
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
