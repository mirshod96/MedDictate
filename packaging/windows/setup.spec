# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller: современный установщик MedDictate-…-Setup.exe (один файл).

Внутри: анимированный интерфейс установки (PyQt6) + payload.zip с собранным приложением.
Сначала соберите приложение (packaging/meddictate.spec) и payload:
    python packaging/windows/make_payload.py dist/MedDictate build/payload
    pyinstaller --noconfirm --clean packaging/windows/setup.spec
Переменные: MEDDICTATE_PAYLOAD_DIR (по умолчанию build/payload), MEDDICTATE_SETUP_SUFFIX (например -cuda).
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parents[1]
PAYLOAD = Path(os.environ.get("MEDDICTATE_PAYLOAD_DIR", ROOT / "build" / "payload"))
SUFFIX = os.environ.get("MEDDICTATE_SETUP_SUFFIX", "")
VERSION = re.search(r'__version__ = "([^"]+)"',
                    (ROOT / "dictation" / "__init__.py").read_text(encoding="utf-8")).group(1)
IS_WIN = sys.platform == "win32"
VERSION_INFO = ROOT / "packaging" / "windows" / "version_info.txt"

a = Analysis(
    [str(ROOT / "packaging" / "windows" / "setup_main.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(PAYLOAD / "payload.zip"), "."),
        (str(PAYLOAD / "payload.json"), "."),
        (str(ROOT / "assets" / "icon.png"), "assets"),
    ],
    hiddenimports=["dictation.installer.ui", "dictation.installer.ops"],
    # установщику нужны только PyQt6 и стандартная библиотека
    excludes=["numpy", "scipy", "faster_whisper", "ctranslate2", "mlx", "mlx_whisper", "torch", "fastapi",
              "uvicorn", "starlette", "cryptography", "sounddevice", "webrtcvad", "huggingface_hub", "PIL",
              "qrcode", "tkinter", "matplotlib", "pkg_resources", "setuptools",
              "PyQt6.QtNetwork", "PyQt6.QtQml", "PyQt6.QtQuick", "PyQt6.QtWebEngineCore", "PyQt6.QtMultimedia"],
)
# Заставка показывается, пока Windows распаковывает Setup.exe (несколько секунд). Ей нужен Tcl/Tk
# из Python; если его нет — собираем без заставки, остальное работает так же.
import importlib.util  # noqa: E402
splash_parts = []
if importlib.util.find_spec("_tkinter") is not None and os.environ.get("MEDDICTATE_NO_SPLASH") != "1":
    splash = Splash(
        str(ROOT / "assets" / "setup_splash.png"),
        binaries=a.binaries, datas=a.datas,
        text_pos=(202, 212), text_size=10, text_color="#9AA4C7",
        text_default="Подготовка установщика…", always_on_top=True,
    )
    splash_parts = [splash, splash.binaries]
else:
    print("WARNING: Tcl/Tk не найден — установщик собирается без заставки")
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, *splash_parts, a.binaries, a.datas, [],
    name=f"MedDictate-{VERSION}-Windows-x64{SUFFIX}-Setup",
    console=False,
    icon=str(ROOT / "assets" / ("icon.ico" if IS_WIN else "icon.png")),
    upx=False,
    uac_admin=False,                 # установка для пользователя — права администратора не нужны
    version=str(VERSION_INFO) if IS_WIN and VERSION_INFO.exists() else None,
)
