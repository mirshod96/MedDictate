"""Где лежат файлы приложения.

* Ресурсы (только чтение): внутри сборки PyInstaller (sys._MEIPASS) или в папке проекта.
* Данные пользователя (конфиг, словари, макросы, модели, сертификаты):
    macOS   — ~/Library/Application Support/MedDictate
    Windows — %APPDATA%\\MedDictate
    Linux   — ~/.config/meddictate
  Переменная окружения MEDDICTATE_HOME переопределяет путь (портативный режим, тесты).
* Логи: macOS — ~/Library/Logs/MedDictate, иначе <данные>/logs.

При первом запуске конфиг и словари копируются из ресурсов. Дальше их можно редактировать,
и обновление приложения их не перезапишет.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import APP_NAME

IS_FROZEN = bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else Path(__file__).resolve().parent.parent


def resource(*parts: str) -> Path:
    return resource_dir().joinpath(*parts)


def user_dir() -> Path:
    override = os.environ.get("MEDDICTATE_HOME")
    if override:
        path = Path(override).expanduser()
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / APP_NAME
    elif sys.platform == "win32":
        path = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    else:
        path = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME.lower()
    path.mkdir(parents=True, exist_ok=True)
    return path


def logs_dir() -> Path:
    if sys.platform == "darwin" and not os.environ.get("MEDDICTATE_HOME"):
        path = Path.home() / "Library" / "Logs" / APP_NAME
    else:
        path = user_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_config_path() -> Path:
    return user_dir() / "config.json"


def ensure_user_files() -> Path:
    """Копирует конфиг и словари по умолчанию в папку пользователя (только отсутствующие файлы)."""
    udir = user_dir()
    cfg = udir / "config.json"
    if not cfg.exists():
        shutil.copy2(resource("config.json"), cfg)
    data_src, data_dst = resource("data"), udir / "data"
    data_dst.mkdir(exist_ok=True)
    for f in data_src.glob("*.json"):
        target = data_dst / f.name
        if not target.exists():
            shutil.copy2(f, target)
    (udir / "models").mkdir(exist_ok=True)
    return cfg


def open_in_file_manager(path: Path) -> None:
    path = Path(path)
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    elif sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 — открытие папки пользователем
    else:
        subprocess.Popen(["xdg-open", str(path)])
