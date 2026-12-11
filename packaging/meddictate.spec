# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller: одна спецификация для macOS (.app) и Windows (папка с MedDictate.exe).

    pyinstaller --noconfirm --clean packaging/meddictate.spec

Переменные окружения:
    MEDDICTATE_CUDA=1  — Windows: включить в сборку DLL cuBLAS/cuDNN из pip-пакетов nvidia-*
                         (сборка вырастет примерно на 1 ГБ, зато GPU NVIDIA работает без отдельной установки CUDA)
"""
import importlib.util
import os
import platform
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
IS_ARM_MAC = IS_MAC and platform.machine() == "arm64"
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "dictation" / "__init__.py").read_text(encoding="utf-8")).group(1)

datas = [
    (str(ROOT / "config.json"), "."),
    (str(ROOT / "data"), "data"),
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "dictation" / "mobile" / "mobile_client.html"), "dictation/mobile"),
]
binaries = []
hiddenimports = collect_submodules("uvicorn") + collect_submodules("dictation") + [
    "websockets", "websockets.legacy", "websockets.asyncio.server", "anyio._backends._asyncio",
]


def have(pkg: str) -> bool:
    return importlib.util.find_spec(pkg) is not None


def add_all(*pkgs: str) -> None:
    for pkg in pkgs:
        if have(pkg):
            d, b, h = collect_all(pkg)
            datas.extend(d)
            binaries.extend(b)
            hiddenimports.extend(h)


def add_metadata(*pkgs: str) -> None:
    for pkg in pkgs:
        try:
            datas.extend(copy_metadata(pkg))
        except Exception:
            pass


# --- движок распознавания ------------------------------------------------------------------
if IS_ARM_MAC:
    add_all("mlx", "mlx_whisper", "tiktoken", "tiktoken_ext")
    hiddenimports += ["scipy.signal", "numba"]
else:
    add_all("faster_whisper", "ctranslate2", "tokenizers", "av", "onnxruntime")

# --- звук и сеть ---------------------------------------------------------------------------
add_all("_sounddevice_data", "webrtcvad")
add_all("vosk")                          # мгновенный движок: libvosk (.dll/.dylib) внутри пакета          # PortAudio (.dll/.dylib) лежит в _sounddevice_data
add_metadata("huggingface_hub", "tqdm", "requests", "filelock", "packaging", "tokenizers",
             "fastapi", "starlette", "pydantic", "uvicorn", "websockets", "numpy", "regex")

# --- платформа -----------------------------------------------------------------------------
if IS_MAC:
    hiddenimports += ["pynput.keyboard._darwin", "pynput.mouse._darwin", "AppKit", "Quartz",
                      "ApplicationServices", "AVFoundation", "objc"]
if IS_WIN:
    hiddenimports += ["keyboard", "pyperclip", "winreg"]

runtime_hooks = []
if IS_WIN and os.environ.get("MEDDICTATE_CUDA") == "1":
    # DLL cuBLAS/cuDNN из pip-пакетов nvidia-cublas-cu12 / nvidia-cudnn-cu12
    import nvidia  # noqa: E402
    for base in nvidia.__path__:
        for dll in Path(base).rglob("*.dll"):
            binaries.append((str(dll), str(Path("nvidia") / dll.relative_to(base).parent)))
    runtime_hooks.append(str(ROOT / "packaging" / "rthook_cuda.py"))

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    runtime_hooks=runtime_hooks,
    # pkg_resources: webrtcvad импортирует его только для Python < 3.8, а хук PyInstaller для него ломается
    # scipy НЕ исключать: mlx_whisper.timing импортирует scipy.signal и numba при загрузке.
    # torch исключён: он нужен mlx_whisper только для конвертации моделей (torch_whisper.py), не для работы.
    excludes=["tkinter", "matplotlib", "torch", "tensorflow", "IPython", "jupyter", "pytest",
              "pkg_resources", "setuptools"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [("X utf8_mode=1", None, "OPTION")],   # UTF-8 для всего ввода-вывода (на Windows по умолчанию cp1252)
    exclude_binaries=True,
    name="MedDictate",
    console=False,                  # оконное приложение без консоли
    disable_windowed_traceback=False,
    icon=str(ROOT / "assets" / ("icon.icns" if IS_MAC else "icon.ico")),
    target_arch="arm64" if IS_ARM_MAC else None,
    codesign_identity=None,         # подпись — в build_macos.sh (с entitlements)
    entitlements_file=None,
    version=(str(ROOT / "packaging" / "windows" / "version_info.txt")
             if IS_WIN and (ROOT / "packaging" / "windows" / "version_info.txt").exists() else None),
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="MedDictate")

if IS_MAC:
    app = BUNDLE(
        coll,
        name="MedDictate.app",
        icon=str(ROOT / "assets" / "icon.icns"),
        bundle_identifier="com.meddictate.app",
        version=VERSION,
        info_plist={
            "CFBundleName": "MedDictate",
            "CFBundleDisplayName": "MedDictate",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSUIElement": True,                    # без значка в Dock — приложение строки меню
            "LSMinimumSystemVersion": "14.0",       # MLX собирается под macOS 14+ (см. build_macos.sh)
            "LSApplicationCategoryType": "public.app-category.medical",
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription":
                "MedDictate использует микрофон для распознавания медицинской диктовки. "
                "Распознавание выполняется на этом Mac, звук никуда не отправляется.",
            "NSLocalNetworkUsageDescription":
                "Локальная сеть нужна, чтобы подключить смартфон как беспроводной микрофон.",
            "NSHumanReadableCopyright": "MedDictate",
        },
    )
