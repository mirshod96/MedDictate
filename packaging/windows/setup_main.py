"""Точка входа современного установщика MedDictate-Setup.exe (собирается packaging/windows/setup.spec).

    MedDictate-Setup.exe                     — установка с анимированным интерфейсом
    MedDictate-Setup.exe --silent            — тихая установка (для ИТ: GPO, SCCM, скрипты)
        [--dir "D:\\Apps\\MedDictate"] [--no-desktop] [--autostart] [--no-launch]
    MedDictate-Setup.exe --self-test --out r.json   — проверка сборки установщика (CI)
"""
import argparse
import json
import os
import sys
import zipfile
from pathlib import Path


def _close_splash() -> None:
    """Закрыть заставку PyInstaller (если сборка с заставкой); без неё модуль бросает разные исключения."""
    if "_PYI_SPLASH_IPC" not in os.environ:
        return
    try:
        import pyi_splash
        pyi_splash.close()
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    for name in ("stdout", "stderr"):                     # оконная сборка без консоли
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    parser = argparse.ArgumentParser(description="Установщик MedDictate")
    parser.add_argument("--silent", action="store_true")
    parser.add_argument("--dir")
    parser.add_argument("--no-desktop", action="store_true")
    parser.add_argument("--autostart", action="store_true")
    parser.add_argument("--no-launch", action="store_true")
    parser.add_argument("--payload", help="путь к payload.zip (для разработки)")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--out")
    args, _ = parser.parse_known_args()

    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    payload = Path(args.payload) if args.payload else base / "payload.zip"

    from dictation.installer import ops

    if args.self_test:
        _close_splash()
        report = {"ok": False}
        try:
            info = ops.read_payload_info(payload)
            with zipfile.ZipFile(payload) as z:
                names = z.namelist()
            __import__("PyQt6.QtWidgets")
            report = {"ok": ops.APP_EXE in names and info.files == len(names), "version": info.version,
                      "files": len(names), "unpacked_gb": round(info.unpacked_bytes / 1e9, 2),
                      "has_app_exe": ops.APP_EXE in names}
        except Exception as exc:  # noqa: BLE001
            report = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        text = json.dumps(report, ensure_ascii=False, indent=2)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        print(text)
        return 0 if report["ok"] else 1

    if args.silent:
        _close_splash()
        target = Path(args.dir) if args.dir else (ops.find_existing() or {}).get("dir", ops.default_install_dir())
        opts = ops.InstallOptions(target_dir=Path(target), desktop_shortcut=not args.no_desktop,
                                  autostart=args.autostart, launch_after=not args.no_launch)
        try:
            exe = ops.install(payload, opts)
        except Exception as exc:  # noqa: BLE001
            print(f"Ошибка установки: {exc}", file=sys.stderr)
            return 1
        if opts.launch_after:
            ops.launch(exe)
        return 0

    from dictation.installer.ui import run_gui
    return run_gui(payload)


if __name__ == "__main__":
    sys.exit(main())
