"""Логика установки и удаления (без интерфейса — её же использует тихий режим и тесты).

Установка «для текущего пользователя», без прав администратора (как у Chrome, VS Code, Discord):
  программа      — %LOCALAPPDATA%\\Programs\\MedDictate
  ярлыки         — меню «Пуск» (+ рабочий стол по желанию)
  «Приложения»   — HKCU\\...\\Uninstall\\MedDictate  (удаление из Параметров Windows)
  автозапуск     — HKCU\\...\\Run (тот же ключ, что в настройках приложения)
Данные пользователя (%APPDATA%\\MedDictate: модели, словари, настройки) установщик не трогает;
при удалении их удаление — отдельный выбор пользователя.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .. import APP_NAME, __version__

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"
APP_EXE = "MedDictate.exe"
MARKER = ".meddictate-install"                       # метка: эту папку создал наш установщик
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MedDictate"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
INNO_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{6E1C2A4B-7D3F-4C59-9B2E-8F1A0D5C3E77}_is1"
_NO_WINDOW = 0x08000000

ProgressFn = Callable[[int, float, str], None]       # (номер этапа, доля 0..1, текст)

STEPS = ["Подготовка", "Копирование файлов", "Ярлыки и меню «Пуск»", "Регистрация в Windows"]


@dataclass
class InstallOptions:
    target_dir: Path
    desktop_shortcut: bool = True
    start_menu: bool = True
    autostart: bool = False
    launch_after: bool = True


@dataclass
class PayloadInfo:
    version: str = __version__
    files: int = 0
    unpacked_bytes: int = 0
    variant: str = ""
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------------------------
# пути и окружение
# ---------------------------------------------------------------------------------------------
def default_install_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Programs" / APP_NAME


def user_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / APP_NAME


def start_menu_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def desktop_dir() -> Path:
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"


def read_payload_info(payload: Path) -> PayloadInfo:
    meta = payload.with_suffix(".json")
    if meta.exists():
        data = json.loads(meta.read_text(encoding="utf-8"))
        return PayloadInfo(version=data.get("version", __version__), files=data.get("files", 0),
                           unpacked_bytes=data.get("unpacked_bytes", 0), variant=data.get("variant", ""))
    with zipfile.ZipFile(payload) as z:
        infos = z.infolist()
        return PayloadInfo(files=len(infos), unpacked_bytes=sum(i.file_size for i in infos))


def free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def safe_target(path: Path) -> Optional[str]:
    """Текст ошибки, если в эту папку ставить нельзя (корень диска, системные папки, чужие файлы)."""
    p = Path(path).resolve()
    if p.parent == p or len(p.parts) < 2:
        return "Нельзя устанавливать в корень диска"
    blocked = {Path(os.environ.get(v, "")).resolve() for v in ("WINDIR", "SYSTEMROOT") if os.environ.get(v)}
    if any(p == b or b in p.parents for b in blocked):
        return "Нельзя устанавливать в системную папку Windows"
    if p.exists() and any(p.iterdir()) and not (p / MARKER).exists() and not (p / APP_EXE).exists():
        return "Папка не пустая и не похожа на установку MedDictate — выберите другую"
    return None


# ---------------------------------------------------------------------------------------------
# существующая установка / запущенное приложение
# ---------------------------------------------------------------------------------------------
def _reg_read(key: str, name: str) -> Optional[str]:
    if not IS_WINDOWS:
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return None


def find_existing() -> Optional[dict]:
    """Уже установленная версия (наш установщик) — для режима обновления."""
    loc = _reg_read(UNINSTALL_KEY, "InstallLocation")
    if loc and Path(loc, APP_EXE).exists():
        return {"dir": Path(loc), "version": _reg_read(UNINSTALL_KEY, "DisplayVersion") or "?"}
    return None


def find_classic_install() -> Optional[Path]:
    """Установка классическим установщиком (Inno Setup) из версий 1.0.x."""
    uninst = _reg_read(INNO_KEY, "UninstallString")
    if uninst:
        exe = Path(uninst.strip('"'))
        if exe.exists():
            return exe
    return None


def close_running_app() -> bool:
    """Закрывает запущенный MedDictate перед заменой файлов. True — что-то было закрыто."""
    if not IS_WINDOWS:
        return False
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {APP_EXE}", "/NH"], capture_output=True, text=True,
                         creationflags=_NO_WINDOW)
    if APP_EXE.lower() not in out.stdout.lower():
        return False
    subprocess.run(["taskkill", "/IM", APP_EXE, "/F"], capture_output=True, creationflags=_NO_WINDOW)
    time.sleep(1.0)
    return True


# ---------------------------------------------------------------------------------------------
# ярлыки и реестр
# ---------------------------------------------------------------------------------------------
def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def create_shortcut(lnk: Path, target: Path, workdir: Path, description: str) -> None:
    if not IS_WINDOWS:
        lnk.parent.mkdir(parents=True, exist_ok=True)
        lnk.write_text(f"[shortcut]\ntarget={target}\n", encoding="utf-8")   # для тестов вне Windows
        return
    lnk.parent.mkdir(parents=True, exist_ok=True)
    script = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(lnk)});"
              f"$s.TargetPath={_ps_quote(target)};$s.WorkingDirectory={_ps_quote(workdir)};"
              f"$s.IconLocation={_ps_quote(str(target) + ',0')};$s.Description={_ps_quote(description)};$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                   check=True, capture_output=True, creationflags=_NO_WINDOW)


def register_uninstall(target: Path, size_bytes: int, version: str) -> None:
    if not IS_WINDOWS:
        return
    import winreg
    exe = str(target / APP_EXE)
    values = {
        "DisplayName": APP_NAME, "DisplayVersion": version, "Publisher": APP_NAME,
        "DisplayIcon": f"{exe},0", "InstallLocation": str(target),
        "UninstallString": f'"{exe}" --uninstall', "QuietUninstallString": f'"{exe}" --uninstall --silent',
        "Comments": "Локальная медицинская голосовая диктовка",
    }
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, val in values.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, int(size_bytes // 1024))
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)


def set_autostart(target: Optional[Path]) -> None:
    if not IS_WINDOWS:
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if target is not None:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, f'"{target / APP_EXE}"')
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


# ---------------------------------------------------------------------------------------------
# установка
# ---------------------------------------------------------------------------------------------
def install(payload: Path, opts: InstallOptions, progress: Optional[ProgressFn] = None,
            cancelled: Callable[[], bool] = lambda: False) -> Path:
    say = progress or (lambda i, f, t: None)
    info = read_payload_info(payload)
    target = Path(opts.target_dir)

    # 1. подготовка
    say(0, 0.0, "Проверка места на диске…")
    err = safe_target(target)
    if err:
        raise RuntimeError(err)
    need = int(info.unpacked_bytes * 1.05) + 50_000_000
    if free_bytes(target) < need:
        raise RuntimeError(f"Недостаточно места: нужно {need / 1e9:.1f} ГБ")
    classic = find_classic_install()
    if classic is not None:
        say(0, 0.3, "Удаление старой версии (классический установщик)…")
        if IS_WINDOWS:
            subprocess.run([str(classic), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                           creationflags=_NO_WINDOW, timeout=300)
    say(0, 0.6, "Закрытие запущенного MedDictate…")
    close_running_app()
    if target.exists() and ((target / MARKER).exists() or (target / APP_EXE).exists()):
        shutil.rmtree(target, ignore_errors=True)          # обновление: убираем старые файлы целиком
    target.mkdir(parents=True, exist_ok=True)
    say(0, 1.0, "Готово к копированию")

    # 2. распаковка
    with zipfile.ZipFile(payload) as z:
        members = z.infolist()
        total = sum(m.file_size for m in members) or 1
        done = 0
        root = target.resolve()
        for m in members:
            if cancelled():
                raise RuntimeError("Установка отменена")
            dest = (target / m.filename).resolve()
            if root not in dest.parents and dest != root:     # защита от «../» в архиве
                raise RuntimeError(f"Недопустимый путь в архиве: {m.filename}")
            if m.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(dest, "wb") as out:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    say(1, done / total, f"{done / 1e6:,.0f} из {total / 1e6:,.0f} МБ".replace(",", " "))
    (target / MARKER).write_text(json.dumps({"version": info.version, "installed": time.time()}), encoding="utf-8")

    # 3. ярлыки
    exe = target / APP_EXE
    lnk_name = f"{APP_NAME}.lnk"
    if opts.start_menu:
        say(2, 0.3, "Меню «Пуск»…")
        create_shortcut(start_menu_dir() / lnk_name, exe, target, "Медицинская голосовая диктовка")
    if opts.desktop_shortcut:
        say(2, 0.7, "Рабочий стол…")
        create_shortcut(desktop_dir() / lnk_name, exe, target, "Медицинская голосовая диктовка")
    say(2, 1.0, "Ярлыки созданы")

    # 4. регистрация
    say(3, 0.4, "Запись в «Установленные приложения»…")
    register_uninstall(target, info.unpacked_bytes, info.version)
    set_autostart(target if opts.autostart else None)
    say(3, 1.0, "Готово")
    log.info("MedDictate %s установлен в %s", info.version, target)
    return exe


def launch(exe: Path) -> None:
    if IS_WINDOWS:
        subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True,
                         creationflags=0x00000008 | 0x00000200)   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        subprocess.Popen([str(exe)], cwd=str(exe.parent), start_new_session=True)


# ---------------------------------------------------------------------------------------------
# удаление (запускается из установленного MedDictate.exe --uninstall)
# ---------------------------------------------------------------------------------------------
def close_other_instances() -> None:
    """Закрывает работающий MedDictate (значок в трее), кроме текущего процесса-деинсталлятора."""
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/F", "/FI", f"IMAGENAME eq {APP_EXE}", "/FI", f"PID ne {os.getpid()}"],
                       capture_output=True, creationflags=_NO_WINDOW)
        time.sleep(1.0)


def uninstall(target: Path, remove_user_data: bool, progress: Optional[ProgressFn] = None) -> None:
    say = progress or (lambda i, f, t: None)
    target = Path(target)
    say(0, 0.05, "Закрытие MedDictate…")
    close_other_instances()
    say(0, 0.2, "Удаление ярлыков…")
    for lnk in (start_menu_dir() / f"{APP_NAME}.lnk", desktop_dir() / f"{APP_NAME}.lnk"):
        try:
            lnk.unlink()
        except FileNotFoundError:
            pass
    say(0, 0.5, "Удаление из автозапуска и списка программ…")
    set_autostart(None)
    if IS_WINDOWS:
        import winreg
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
        except OSError:
            pass
    if remove_user_data:
        say(0, 0.7, "Удаление моделей, словарей и настроек…")
        shutil.rmtree(user_data_dir(), ignore_errors=True)
    say(0, 0.9, "Удаление файлов программы…")
    running_from_target = Path(sys.executable).resolve().parent == target.resolve()
    if running_from_target and IS_WINDOWS:
        # собственный exe удалить нельзя, пока он работает — удаляем после выхода
        subprocess.Popen(f'cmd /c timeout /t 3 /nobreak >nul & rmdir /s /q "{target}"', shell=True,
                         creationflags=_NO_WINDOW)
    elif (target / MARKER).exists() or (target / APP_EXE).exists():
        shutil.rmtree(target, ignore_errors=True)
    say(0, 1.0, "Готово")
