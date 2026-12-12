"""Диагностика компьютера и подбор модели распознавания, которая на нём будет успевать за речью.

Что проверяется (1–2 с, без интернета):
  * процессор, число потоков, оперативная и свободная дисковая память;
  * видеокарта NVIDIA (имя, видеопамять) и можно ли ей пользоваться (есть ли CUDA в этой сборке);
  * Apple Silicon (M1…M5) и объём общей памяти;
  * короткий тест скорости вычислений (матричное умножение NumPy) — по нему оценивается,
    сколько секунд займёт распознавание одной секунды речи для каждой модели.

Оценки приблизительные: после установки программа всё равно измеряет реальную скорость
и подскажет модель поменьше, если компьютер не успевает (см. controller._track_speed).
"""
from __future__ import annotations

import ctypes
import logging
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


@dataclass
class SystemInfo:
    os_name: str = ""
    cpu_name: str = ""
    threads: int = 1
    ram_gb: float = 0.0
    free_disk_gb: float = 0.0
    gpu_name: str = ""
    gpu_vram_gb: float = 0.0
    nvidia_present: bool = False
    cuda_usable: bool = False
    apple_silicon: bool = False
    gflops: float = 0.0


@dataclass
class Recommendation:
    repo: str
    title: str
    rtf: float                     # оценка: секунд распознавания на 1 секунду речи
    summary: str                   # одна строка для пользователя
    details: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    mode: str = "instant"          # instant | hybrid | accurate — см. controller
    vosk_large: bool = False       # хватает памяти для большой (точной) модели Vosk


# ---------------------------------------------------------------------------------------------
# сбор сведений
# ---------------------------------------------------------------------------------------------
def _run(cmd: list, timeout: float = 4) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=_NO_WINDOW).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    if sys.platform == "darwin":
        name = _run(["sysctl", "-n", "machdep.cpu.brand_string"])
        if name:
            return name
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="ignore").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def ram_gb() -> float:
    if sys.platform == "win32":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return st.ullTotalPhys / 1024 ** 3
        return 0.0
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except (ValueError, OSError, AttributeError):
        return 0.0


def nvidia_gpu() -> tuple:
    """(имя, видеопамять ГБ) первой видеокарты NVIDIA или ("", 0)."""
    exe = shutil.which("nvidia-smi")
    if exe is None and sys.platform == "win32":
        cand = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        exe = str(cand) if cand.exists() else None
    if not exe:
        return "", 0.0
    out = _run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if not out:
        return "", 0.0
    name, _, mem = out.splitlines()[0].partition(",")
    try:
        return name.strip(), float(mem.strip()) / 1024
    except ValueError:
        return name.strip(), 0.0


def cuda_usable() -> bool:
    """Видит ли движок видеокарту И есть ли библиотеки cuBLAS (в варианте сборки -cuda они встроены)."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() <= 0:
            return False
    except Exception:  # noqa: BLE001
        return False
    if sys.platform == "win32":
        for dll in ("cublas64_12.dll", "cublasLt64_12.dll"):
            try:
                ctypes.WinDLL(dll)
            except OSError:
                return False
    return True


def cpu_benchmark(seconds: float = 0.8) -> float:
    """Скорость вычислений в ГФЛОПС (матричное умножение float32, все ядра через BLAS NumPy)."""
    try:
        import numpy as np
    except ImportError:
        return 0.0
    n = 512
    a = np.random.rand(n, n).astype(np.float32)
    b = np.random.rand(n, n).astype(np.float32)
    a @ b                                                  # прогрев
    ops, t0 = 0, time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        a @ b
        ops += 2 * n ** 3
    return ops / (time.perf_counter() - t0) / 1e9


def collect(cfg=None, benchmark: bool = True) -> SystemInfo:
    from .config import is_apple_silicon
    info = SystemInfo(os_name=f"{platform.system()} {platform.release()}", cpu_name=cpu_name(),
                      threads=os.cpu_count() or 1, ram_gb=ram_gb(), apple_silicon=is_apple_silicon())
    try:
        target = cfg.resolve(cfg.stt.model_dir) if cfg is not None else Path.home()
        while not target.exists() and target.parent != target:
            target = target.parent
        info.free_disk_gb = shutil.disk_usage(target).free / 1024 ** 3
    except OSError:
        pass
    if not info.apple_silicon:
        info.gpu_name, info.gpu_vram_gb = nvidia_gpu()
        info.nvidia_present = bool(info.gpu_name)
        info.cuda_usable = cuda_usable()
    if benchmark:
        info.gflops = cpu_benchmark()
    log.info("Диагностика: %s | %d потоков | ОЗУ %.0f ГБ | GPU %s (CUDA %s) | %.0f ГФЛОПС",
             info.cpu_name, info.threads, info.ram_gb, info.gpu_name or "нет", info.cuda_usable, info.gflops)
    return info


# ---------------------------------------------------------------------------------------------
# рекомендация
# ---------------------------------------------------------------------------------------------
# Грубая модель скорости на процессоре (int8, beam 1): RTF ≈ K / ГФЛОПС. Коэффициенты подобраны так,
# что Large-v3 Turbo на современном 8-ядерном ноутбуке (~250–400 ГФЛОПС в тесте) даёт ≈0.3.
_CPU_K = {"Large-v3 Turbo": 100.0, "Large-v3": 260.0, "Medium": 80.0, "Small": 28.0}
_RAM_NEED_GB = {"Large-v3 Turbo": 4.0, "Large-v3": 6.0, "Medium": 4.0, "Small": 2.5}
_HYBRID_RTF = 0.3                  # Whisper на процессоре может уточнять фразы без отставания
_GOOD_RTF = 0.5                    # успевает с запасом: текст появляется почти сразу после паузы


def speed_words(rtf: float) -> str:
    if rtf <= 0.25:
        return "текст почти мгновенно"
    if rtf <= 0.5:
        return "текст почти сразу после паузы"
    if rtf <= 0.9:
        return "небольшая задержка"
    return "заметная задержка — компьютер не успевает за речью"


LARGE_VOSK_RAM_GB = 15.0


def recommend(info: SystemInfo, backend: str, catalog: list) -> Recommendation:
    reco = _recommend(info, backend, catalog)
    reco.vosk_large = info.ram_gb >= LARGE_VOSK_RAM_GB and (info.free_disk_gb == 0 or info.free_disk_gb > 5)
    return reco


def _recommend(info: SystemInfo, backend: str, catalog: list) -> Recommendation:
    by_title = {m.title: m for m in catalog}
    warn = []
    if info.free_disk_gb and info.free_disk_gb < 3:
        warn.append(f"Мало места на диске: {info.free_disk_gb:.1f} ГБ свободно.")

    if backend == "mlx":
        if info.ram_gb >= 15:
            pick, rtf = "Large-v3 Turbo", 0.12
        elif info.ram_gb >= 7.5:
            pick, rtf = "Large-v3 Turbo (4-bit)" if info.ram_gb < 12 else "Large-v3 Turbo", 0.15
        else:
            pick, rtf = "Small", 0.08
        m = by_title.get(pick) or catalog[0]
        details = [f"Apple Silicon, общая память {info.ram_gb:.0f} ГБ — распознавание на графическом ядре (Metal)."]
        return Recommendation(m.repo, m.title, rtf, f"{m.title}: ≈{rtf:.2f} с на 1 с речи — {speed_words(rtf)}",
                              details, warn, "hybrid")

    if info.cuda_usable:
        vram = info.gpu_vram_gb
        pick, rtf = ("Large-v3", 0.08) if vram >= 6 else ("Large-v3 Turbo", 0.06)
        m = by_title.get(pick) or catalog[0]
        return Recommendation(m.repo, m.title, rtf, f"{m.title}: ≈{rtf:.2f} с на 1 с речи — {speed_words(rtf)}",
                              [f"Видеокарта {info.gpu_name} ({vram:.0f} ГБ) — распознавание на GPU."], warn, "hybrid")

    if info.nvidia_present:
        warn.append(f"Найдена видеокарта {info.gpu_name}, но в этой сборке нет библиотек CUDA. Установите "
                    "вариант MedDictate «-cuda» — распознавание станет в 5–10 раз быстрее.")

    gflops = max(info.gflops, 1.0)
    best = None
    for title in ("Large-v3 Turbo", "Medium", "Small"):     # от точной к быстрой
        if title not in by_title or info.ram_gb and info.ram_gb < _RAM_NEED_GB[title]:
            continue
        rtf = _CPU_K[title] / gflops
        if rtf <= _GOOD_RTF:
            best = (title, rtf)
            break
    if best is None:
        title = "Small" if "Small" in by_title else catalog[-1].title
        best = (title, _CPU_K.get(title, 28.0) / gflops)
    title, rtf = best
    m = by_title[title]
    details = [f"Распознавание на процессоре ({info.threads} потоков, тест {info.gflops:.0f} ГФЛОПС)."]
    # Whisper на процессоре конкурирует с мгновенным движком: уточнение — только с большим запасом
    mode = "hybrid" if rtf <= _HYBRID_RTF and info.threads >= 8 else "instant"
    if mode == "instant":
        details.append("Whisper на этом компьютере не успевает за речью — включён мгновенный ввод (Vosk): "
                       "слова появляются прямо во время речи.")
    return Recommendation(m.repo, m.title, rtf, f"{m.title}: ≈{rtf:.2f} с на 1 с речи — {speed_words(rtf)}",
                          details, warn, mode)


def estimate_rtf(info: SystemInfo, backend: str, title: str) -> Optional[float]:
    """Оценка скорости для любой модели из каталога (для подписей в списке)."""
    if backend == "mlx" or info.cuda_usable:
        return None
    k = _CPU_K.get(title.replace(" (8-bit)", "").replace(" (4-bit)", ""))
    return k / max(info.gflops, 1.0) if k else None
