"""MedDictate — локальная медицинская голосовая диктовка (Windows / macOS + смартфон по Wi-Fi).

    MedDictate                        — обычный запуск (данные в папке пользователя)
    MedDictate --config path.json     — свой конфиг (портативный режим, разработка)
    MedDictate --list-devices         — список аудиоустройств
    MedDictate --no-mobile            — без моста смартфона
    MedDictate --self-test [--out f]  — проверка сборки без GUI (для CI и поддержки), код возврата 0/1
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def fix_std_streams() -> None:
    """В оконной сборке PyInstaller (без консоли) sys.stdout/stderr = None — библиотеки падают при записи."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def setup_logging(log_dir: Path) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    handlers = []
    fh = RotatingFileHandler(log_dir / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    handlers.append(fh)
    if sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)():
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        handlers.append(ch)
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)
    for noisy in ("faster_whisper", "uvicorn", "uvicorn.error", "httpx", "huggingface_hub", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def restart_app() -> None:
    from PyQt6.QtCore import QProcess
    from PyQt6.QtWidgets import QApplication
    from dictation.paths import IS_FROZEN
    args = sys.argv[1:] if IS_FROZEN else [str(Path(__file__).resolve())] + sys.argv[1:]
    QProcess.startDetached(sys.executable, args)
    QApplication.quit()


def show_permission_dialog(platform, issues) -> None:
    from PyQt6.QtWidgets import QMessageBox
    platform.bring_to_front()
    if not issues:
        QMessageBox.information(None, "MedDictate", "Все разрешения macOS выданы.")
        return
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("MedDictate — нужны разрешения macOS")
    box.setText("Чтобы диктовка работала, выдайте разрешения в «Системные настройки» → "
                "«Конфиденциальность и безопасность». После выдачи «Универсального доступа» "
                "перезапустите MedDictate.")
    box.setInformativeText("\n\n".join(f"• {i.title}\n{i.hint}" for i in issues))
    open_btn = box.addButton("Открыть настройки", QMessageBox.ButtonRole.AcceptRole)
    box.addButton("Позже", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    if box.clickedButton() is open_btn:
        platform.open_settings(issues[0].kind)


def show_about(cfg, recognizer) -> None:
    from PyQt6.QtWidgets import QMessageBox
    from dictation import APP_NAME, __version__
    from dictation.paths import logs_dir, user_dir
    QMessageBox.about(None, f"О программе {APP_NAME}", (
        f"<h3>{APP_NAME} {__version__}</h3>"
        "<p>Локальная медицинская голосовая диктовка.<br>Распознавание выполняется на этом компьютере.</p>"
        f"<p><b>Движок:</b> {recognizer.device_info or cfg.stt.resolved_backend()}<br>"
        f"<b>Данные:</b> {user_dir()}<br><b>Логи:</b> {logs_dir()}</p>"
        "<p style='color:gray'>Перед внесением в медицинскую документацию текст должен быть проверен врачом.</p>"))


def main() -> int:
    fix_std_streams()
    parser = argparse.ArgumentParser(description="MedDictate — локальная медицинская диктовка")
    parser.add_argument("--config", help="путь к config.json (по умолчанию — папка пользователя)")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--no-mobile", action="store_true", help="не запускать мост смартфона")
    parser.add_argument("--self-test", action="store_true", help="проверка сборки без интерфейса")
    parser.add_argument("--out", help="файл для результата --self-test (JSON)")
    parser.add_argument("--uninstall", action="store_true", help="удалить MedDictate (из «Установленных приложений»)")
    parser.add_argument("--silent", action="store_true", help="вместе с --uninstall: без окон")
    args, _qt_args = parser.parse_known_args()

    if args.self_test:
        from dictation.selftest import run_self_test
        return run_self_test(args.out)
    if args.uninstall:
        from dictation.installer import ops
        target = Path(sys.executable).resolve().parent
        if args.silent:
            ops.uninstall(target, remove_user_data=False)
            return 0
        from dictation.installer.ui import run_gui
        return run_gui(uninstall_dir=target)
    if args.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return 0

    from dictation import APP_NAME, __version__, model_manager, paths
    from dictation.config import migrate_config_file
    config_path = Path(args.config).resolve() if args.config else paths.ensure_user_files()
    setup_logging(paths.logs_dir())
    try:
        migrate_config_file(config_path)
    except Exception:  # noqa: BLE001
        logging.getLogger("main").exception("Не удалось обновить config.json")
    log = logging.getLogger("main")
    log.info("%s %s запускается (%s, frozen=%s)", APP_NAME, __version__, sys.platform, paths.IS_FROZEN)

    from PyQt6.QtCore import QLockFile
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket
    from PyQt6.QtGui import QIcon
    from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(QIcon(str(paths.resource("assets", "icon.png"))))
    app.setQuitOnLastWindowClosed(False)            # приложение живёт в строке меню / трее

    import getpass
    instance_name = f"{APP_NAME}-{getpass.getuser()}"   # os.getlogin() падает при запуске из Finder
    lock = QLockFile(str(paths.user_dir() / "meddictate.lock"))
    if not lock.tryLock(3000):                      # 3 с — успевает завершиться процесс при перезапуске
        # уже запущено: просим первую копию показать панель (если её скрыли или значок не виден)
        sock = QLocalSocket()
        sock.connectToServer(instance_name)
        if sock.waitForConnected(1000):
            sock.write(b"show")
            sock.waitForBytesWritten(1000)
            sock.disconnectFromServer()
        else:
            QMessageBox.information(None, APP_NAME, f"{APP_NAME} уже запущен — значок в строке меню (трее).")
        return 0

    from dictation.config import AppConfig
    from dictation.platforms import get_platform
    platform = get_platform()
    cfg = AppConfig.load(config_path)
    platform.prepare_app(app, cfg.ui.hide_dock_icon)

    # --- мастер первого запуска: модель распознавания -----------------------------------
    if not model_manager.setup_complete(cfg):
        from dictation.ui.model_dialog import ModelDialog
        platform.bring_to_front()
        if ModelDialog(cfg, config_path, first_run=True).exec() != QDialog.DialogCode.Accepted:
            return 0
        cfg = AppConfig.load(config_path)
    if args.no_mobile:
        cfg.mobile.enabled = False
    if cfg.stt.offline_mode:
        os.environ["HF_HUB_OFFLINE"] = "1"          # до импорта движков: никаких обращений к сети
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

    from dictation.controller import DictationController
    from dictation.ui.bridge import UiBridge
    from dictation.ui.hud import HudWidget
    from dictation.ui.tray import TrayMenu

    bridge = UiBridge()
    controller = DictationController(cfg, platform, sinks=[bridge])

    # --- Mobile Mic Bridge ---------------------------------------------------------------
    server, dialogs = None, {}
    if cfg.mobile.enabled:
        try:
            from dictation.mobile.mobile_mic_server import MobileMicServer
            server = MobileMicServer(cfg.mobile, controller, cfg.base_dir)
            server.on_pairing_changed = bridge.pairing
            server.on_tunnel_changed = bridge.pairing          # адрес туннеля готов → обновить QR
            controller.add_sink(server)
            server.start()
            if cfg.mobile.remote_access:
                import threading as _th
                _th.Thread(target=server.start_remote, daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            log.exception("Мост смартфона не запущен")
            bridge.error(f"Мост смартфона не запущен: {exc}")
            server = None

    def show_qr() -> None:
        if server is None:
            return
        if "qr" not in dialogs:
            from dictation.ui.qr_dialog import PairingDialog
            dialogs["qr"] = PairingDialog(server, bridge)
        platform.bring_to_front()
        dialogs["qr"].refresh()
        dialogs["qr"].show()
        dialogs["qr"].raise_()
        dialogs["qr"].activateWindow()

    def show_model() -> None:
        from dictation.ui.model_dialog import ModelDialog
        platform.bring_to_front()
        if ModelDialog(AppConfig.load(config_path), config_path).exec() == QDialog.DialogCode.Accepted:
            if QMessageBox.question(None, APP_NAME, "Модель изменена. Перезапустить приложение сейчас?") \
                    == QMessageBox.StandardButton.Yes:
                restart_app()

    def show_corrections() -> None:
        from dictation.ui.corrections_dialog import CorrectionsDialog
        platform.bring_to_front()
        CorrectionsDialog(cfg, list(controller.recent_texts),
                          on_saved=lambda: controller.load_profile(controller.snapshot()["profile"])).exec()

    def show_settings() -> None:
        from dictation.ui.settings_dialog import SettingsDialog
        platform.bring_to_front()
        SettingsDialog(config_path, on_model=show_model, on_restart=restart_app).exec()

    hud_menu = [("Настройки…", show_settings)]
    if server:
        hud_menu.append(("Подключить смартфон (QR-код)…", show_qr))
    hud_menu += [("Мои исправления…", show_corrections), ("Диагностика и модель…", show_model), None,
                 ("Скрыть панель (вернуть — снова открыть MedDictate)", lambda: hud.hide()), None,
                 (f"Выйти из {APP_NAME}", app.quit)]
    hud = HudWidget(bridge, controller, platform, cfg.hotkeys, show_preview=cfg.privacy.show_preview,
                    on_show_qr=show_qr if server else None, menu_actions=hud_menu)

    def show_hud() -> None:
        hud.show()
        hud.raise_()
        tray.hud_act.setChecked(True)
        platform.bring_to_front()

    bridge.show_requested.connect(show_hud)
    local_server = QLocalServer()
    QLocalServer.removeServer(instance_name)         # остаток после аварийного завершения
    if local_server.listen(instance_name):
        def on_new_connection() -> None:
            conn = local_server.nextPendingConnection()
            if conn is not None:
                conn.readyRead.connect(lambda c=conn: (c.readAll(), bridge.show_requested.emit()))
        local_server.newConnection.connect(on_new_connection)
    on_permissions = None
    if platform.name == "macos":
        on_permissions = lambda: show_permission_dialog(platform, platform.check_permissions(request=False))  # noqa: E731
    tray = TrayMenu(app, bridge, controller, hud, on_show_qr=show_qr if server else None,
                    on_permissions=on_permissions,
                    extra=[("Настройки…", show_settings), ("Мои исправления…", show_corrections),
                           ("Диагностика и модель…", show_model),
                           ("О программе", lambda: show_about(cfg, controller.recognizer))])
    if cfg.ui.show_hud:
        hud.show()
    tray.hud_act.setChecked(hud.isVisible())

    def shutdown() -> None:
        controller.shutdown()
        if server is not None:
            server.stop()
        tray.tray.hide()
        local_server.close()
        lock.unlock()

    # нет права вставлять текст → показать окно разрешений (не чаще раза в 2 минуты)
    import time as _time
    last_perm = {"t": 0.0}

    def on_permission(_kind: str) -> None:
        if platform.name == "macos" and _time.monotonic() - last_perm["t"] > 120:
            last_perm["t"] = _time.monotonic()
            show_permission_dialog(platform, platform.check_permissions(request=True))

    bridge.permission_requested.connect(on_permission)

    # телефон подключился → закрыть окно QR и вернуть фокус в программу, куда диктуют
    from PyQt6.QtCore import QTimer

    def on_phone(connected: bool, _info: str) -> None:
        dlg = dialogs.get("qr")
        if connected and dlg is not None and dlg.isVisible():
            def close_and_refocus() -> None:
                dlg.hide()
                platform.ensure_focus(platform.get_focus_target())
            QTimer.singleShot(1800, close_and_refocus)

    bridge.phone_changed.connect(on_phone)

    app.aboutToQuit.connect(shutdown)
    controller.start()

    if platform.name == "macos":
        issues = platform.check_permissions(request=True)
        if issues:
            show_permission_dialog(platform, issues)
    return app.exec()


if __name__ == "__main__":
    code = main()
    logging.shutdown()
    # Жёсткое завершение: фоновые потоки (MLX, сервер смартфона, перехват клавиатуры) не должны
    # удерживать процесс после «Выход» — иначе приложение «не закрывается».
    os._exit(code or 0)
