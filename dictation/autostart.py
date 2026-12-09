"""Запуск при входе в систему: LaunchAgent (macOS) или ключ Run в реестре пользователя (Windows)."""
from __future__ import annotations

import logging
import plistlib
import sys
from pathlib import Path

from . import APP_NAME, BUNDLE_ID
from .paths import IS_FROZEN, resource

log = logging.getLogger(__name__)
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _command() -> list:
    if IS_FROZEN:
        return [sys.executable]
    exe = sys.executable
    if sys.platform == "win32" and exe.lower().endswith("python.exe"):
        exe = exe[:-10] + "pythonw.exe"            # без окна консоли
    return [exe, str(resource("main.py"))]


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{BUNDLE_ID}.plist"


def is_supported() -> bool:
    return sys.platform in ("darwin", "win32")


def is_enabled() -> bool:
    if sys.platform == "darwin":
        return _plist_path().exists()
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                winreg.QueryValueEx(key, APP_NAME)
                return True
        except OSError:
            return False
    return False


def set_enabled(enabled: bool) -> None:
    if sys.platform == "darwin":
        path = _plist_path()
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as fh:
                plistlib.dump({"Label": BUNDLE_ID, "ProgramArguments": _command(),
                               "RunAtLoad": True, "ProcessType": "Interactive"}, fh)
        elif path.exists():
            path.unlink()
    elif sys.platform == "win32":
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, " ".join(f'"{p}"' for p in _command()))
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except OSError:
                    pass
    log.info("Автозапуск %s", "включён" if enabled else "выключен")
