"""Каталог моделей Whisper и их загрузка в папку пользователя.

После загрузки конфиг указывает на локальную папку и включает offline_mode:
дальше приложение не обращается к сети вообще.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .config import AppConfig

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelInfo:
    repo: str
    title: str
    size_gb: float
    note: str = ""

    @property
    def folder(self) -> str:
        return self.repo.split("/")[-1]


CATALOG = {
    "mlx": [
        ModelInfo("mlx-community/whisper-large-v3-turbo", "Large-v3 Turbo", 1.6,
                  "Почти как Large-v3, но в несколько раз быстрее"),
        ModelInfo("mlx-community/whisper-large-v3-mlx", "Large-v3", 3.1,
                  "Максимальная точность, нужно ≥16 ГБ памяти"),
        ModelInfo("mlx-community/whisper-large-v3-mlx-8bit", "Large-v3 (8-bit)", 1.7,
                  "Точность Large-v3 при меньшем объёме памяти"),
        ModelInfo("mlx-community/whisper-large-v3-turbo-q4", "Large-v3 Turbo (4-bit)", 0.5,
                  "Для Mac с 8 ГБ памяти"),
        ModelInfo("mlx-community/whisper-small-mlx", "Small", 0.5, "Быстро, но заметно хуже на терминах"),
    ],
    "faster-whisper": [
        ModelInfo("mobiuslabsgmbh/faster-whisper-large-v3-turbo", "Large-v3 Turbo", 1.6,
                  "Точнее Medium и Small; для видеокарты NVIDIA или мощного процессора"),
        ModelInfo("Systran/faster-whisper-large-v3", "Large-v3", 3.1,
                  "Максимальная точность, нужна видеокарта NVIDIA (≥6 ГБ)"),
        ModelInfo("Systran/faster-whisper-medium", "Medium", 1.5, "Компромисс точности и скорости"),
        ModelInfo("Systran/faster-whisper-small", "Small", 0.5, "Самая быстрая; хуже на редких терминах"),
    ],
}

_WEIGHT_FILES = ("model.bin", "weights.npz", "weights.safetensors", "model.safetensors")


def models_root(cfg: AppConfig) -> Path:
    return cfg.resolve(cfg.stt.model_dir)


def model_path(cfg: AppConfig, info: ModelInfo) -> Path:
    return models_root(cfg) / cfg.stt.resolved_backend() / info.folder


def is_model_dir(path: Path) -> bool:
    return path.is_dir() and (path / "config.json").exists() and any((path / f).exists() for f in _WEIGHT_FILES)


def configured_model_ref(cfg: AppConfig) -> str:
    return cfg.stt.mlx_model if cfg.stt.resolved_backend() == "mlx" else cfg.stt.model


def is_installed(cfg: AppConfig) -> bool:
    """Модель из конфига лежит локально (относительные пути — от папки пользователя)."""
    ref = configured_model_ref(cfg)
    return is_model_dir(cfg.resolve(Path(ref).expanduser()))


def installed_models(cfg: AppConfig) -> list:
    return [m for m in CATALOG.get(cfg.stt.resolved_backend(), []) if is_model_dir(model_path(cfg, m))]


def dir_size(path: Path) -> int:
    total = 0
    if path.exists():
        for f in path.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
    return total


def download(cfg: AppConfig, info: ModelInfo, on_done: Callable[[Optional[str]], None]) -> threading.Thread:
    """Скачивает модель в фоне; on_done(None) — успех, on_done("текст ошибки") — неудача.
    Прогресс вызывающая сторона узнаёт по размеру папки (dir_size)."""
    dest = model_path(cfg, info)

    def run() -> None:
        try:
            from huggingface_hub import snapshot_download
            dest.mkdir(parents=True, exist_ok=True)
            snapshot_download(repo_id=info.repo, local_dir=str(dest),
                              allow_patterns=["*.json", "*.bin", "*.npz", "*.safetensors", "*.txt", "*.tiktoken"])
            if not is_model_dir(dest):
                raise RuntimeError("в загруженной папке нет весов модели")
            on_done(None)
        except Exception as exc:  # noqa: BLE001
            log.exception("Ошибка загрузки модели %s", info.repo)
            on_done(str(exc))

    thread = threading.Thread(target=run, name="model-download", daemon=True)
    thread.start()
    return thread


def activate_model(config_path: Path, cfg: AppConfig, info: ModelInfo) -> None:
    """Прописывает локальную модель в config.json пользователя и включает офлайн-режим."""
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    stt = raw.setdefault("stt", {})
    rel = model_path(cfg, info).relative_to(cfg.base_dir).as_posix()
    stt["mlx_model" if cfg.stt.resolved_backend() == "mlx" else "model"] = rel
    stt["offline_mode"] = True
    config_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")


def set_mode(config_path: Path, mode: str, vosk_large: bool = None) -> None:
    """Режим ввода (instant | hybrid | accurate) — в config.json пользователя."""
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw.setdefault("stt", {})["mode"] = mode
    if vosk_large is not None:
        raw["stt"]["vosk_large"] = bool(vosk_large)
    config_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")


def setup_complete(cfg: AppConfig) -> bool:
    """Всё нужное для выбранного режима уже скачано (иначе — мастер первого запуска)."""
    from .stt_vosk import is_vosk_installed
    mode = cfg.stt.mode
    if mode not in ("instant", "hybrid", "accurate"):
        return False
    if mode in ("instant", "hybrid") and not is_vosk_installed(cfg):
        return False
    return mode == "instant" or is_installed(cfg)
