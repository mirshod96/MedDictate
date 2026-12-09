# Runtime-хук PyInstaller (Windows + MEDDICTATE_CUDA=1): CTranslate2 ищет cuBLAS/cuDNN через PATH.
import os
import sys
from pathlib import Path

_base = Path(getattr(sys, "_MEIPASS", "")) / "nvidia"
if _base.is_dir():
    for _bin in {p.parent for p in _base.rglob("*.dll")}:
        os.add_dll_directory(str(_bin))
        os.environ["PATH"] = str(_bin) + os.pathsep + os.environ.get("PATH", "")
