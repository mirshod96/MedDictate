"""Локальное распознавание речи. Два движка с одним интерфейсом:

* MLXRecognizer (stt_mlx.py)       — Apple Silicon: MLX, Metal GPU и общая память;
* FasterWhisperRecognizer (здесь)  — Windows/Linux/Intel Mac: CTranslate2, CUDA или CPU.

Сеть используется только для первой загрузки модели (stt.offline_mode отключает и её).
"""
from __future__ import annotations

import inspect
import logging
import os
import re
from pathlib import Path
from typing import Optional

import numpy as np

from .config import AppConfig, STTConfig

log = logging.getLogger(__name__)
SAMPLE_RATE = 16000  # Whisper ожидает 16 кГц моно


class BaseRecognizer:
    def __init__(self, cfg: STTConfig, language: str):
        self.cfg = cfg
        self.language = language
        self.device_info = ""
        self._hallucinations = [re.compile(p, re.IGNORECASE) for p in cfg.hallucination_patterns]

    @property
    def loaded(self) -> bool:
        raise NotImplementedError

    def load(self) -> None:
        raise NotImplementedError

    def transcribe(self, audio: np.ndarray, initial_prompt: Optional[str] = None,
                   hotwords: Optional[str] = None, fast: bool = False) -> str:
        """fast=True — для живого ввода: один проход (жадный поиск, без повторов с температурой)."""
        raise NotImplementedError

    def count_tokens(self, text: str) -> int:
        return int(len(text) / 2.2) + 1

    def close(self) -> None:
        pass

    @staticmethod
    def to_float(audio: np.ndarray) -> np.ndarray:
        if audio.dtype == np.int16:
            return audio.astype(np.float32) / 32768.0
        return audio.astype(np.float32)

    def accept_segment(self, no_speech_prob: float, avg_logprob: float) -> bool:
        return not (no_speech_prob > self.cfg.no_speech_threshold and avg_logprob < self.cfg.log_prob_threshold)

    def is_hallucination(self, text: str, prompt: Optional[str]) -> bool:
        if any(p.search(text) for p in self._hallucinations):
            return True
        # на тишине Whisper иногда «зачитывает» initial_prompt
        return bool(prompt) and len(text.split()) >= 3 and text.lower().strip(" .,") in prompt.lower()


class FasterWhisperRecognizer(BaseRecognizer):
    def __init__(self, cfg: STTConfig, language: str, model_dir: Path):
        super().__init__(cfg, language)
        self.model_dir = Path(model_dir)
        self.model = None
        self._supports_hotwords = False

    @property
    def loaded(self) -> bool:
        return self.model is not None

    def _resolve_device(self) -> tuple:
        device, compute = self.cfg.device, self.cfg.compute_type
        if device == "auto":
            try:
                import ctranslate2
                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"
        if compute == "auto":
            compute = "float16" if device == "cuda" else "int8"
        return device, compute

    def _create(self, device: str, compute: str):
        from faster_whisper import WhisperModel
        ref = self.cfg.model
        if Path(ref).expanduser().is_dir():
            ref = str(Path(ref).expanduser())
        self.model_dir.mkdir(parents=True, exist_ok=True)
        threads = self.cfg.cpu_threads or max(2, min(8, (os.cpu_count() or 4) // 2 or 2))
        return WhisperModel(ref, device=device, compute_type=compute, download_root=str(self.model_dir),
                            local_files_only=self.cfg.offline_mode, cpu_threads=threads)

    def load(self) -> None:
        device, compute = self._resolve_device()
        log.info("faster-whisper: загрузка %s на %s (%s)…", self.cfg.model, device, compute)
        try:
            self.model = self._create(device, compute)
        except Exception as exc:
            if device != "cuda":
                raise
            log.warning("Не удалось запустить на GPU (%s). Переключаюсь на CPU/int8.", exc)
            device, compute = "cpu", "int8"
            self.model = self._create(device, compute)
        self.on_cpu = device == "cpu"
        self.device_info = f"{Path(self.cfg.model).name} · {device}/{compute}"
        try:
            self._supports_hotwords = "hotwords" in inspect.signature(self.model.transcribe).parameters
        except (TypeError, ValueError):
            self._supports_hotwords = False
        self.transcribe(np.zeros(SAMPLE_RATE // 2, dtype=np.int16))   # прогрев
        log.info("Модель готова: %s", self.device_info)

    def count_tokens(self, text: str) -> int:
        try:
            return len(self.model.hf_tokenizer.encode(text, add_special_tokens=False).ids)
        except Exception:
            return super().count_tokens(text)

    def transcribe(self, audio, initial_prompt=None, hotwords=None, fast=False) -> str:
        if self.model is None:
            raise RuntimeError("Модель не загружена")
        on_cpu = getattr(self, "on_cpu", False)
        beam = 1 if fast else (self.cfg.beam_size_cpu if on_cpu else self.cfg.beam_size)
        temps = [0.0] if fast else ([0.0, 0.4] if on_cpu else [0.0, 0.2, 0.4])
        kwargs = dict(language=self.language, beam_size=beam,
                      initial_prompt=initial_prompt or None, condition_on_previous_text=False,
                      vad_filter=False, without_timestamps=True, temperature=temps)
        if hotwords and self.cfg.use_hotwords and self._supports_hotwords:
            kwargs["hotwords"] = hotwords
        segments, _info = self.model.transcribe(self.to_float(audio), **kwargs)
        parts = []
        for seg in segments:
            if not self.accept_segment(seg.no_speech_prob, seg.avg_logprob):
                continue
            text = seg.text.strip()
            if text and not self.is_hallucination(text, initial_prompt):
                parts.append(text)
        return " ".join(parts).strip()


def create_recognizer(cfg: AppConfig) -> BaseRecognizer:
    from dataclasses import replace
    stt = cfg.stt
    for name in ("mlx_model", "model"):            # локальные модели — относительно папки пользователя
        local = cfg.resolve(Path(getattr(stt, name)).expanduser())
        if local.is_dir():
            stt = replace(stt, **{name: str(local)})
    backend = stt.resolved_backend()
    if backend == "mlx":
        from .stt_mlx import MLXRecognizer
        return MLXRecognizer(stt, cfg.language)
    if backend == "faster-whisper":
        return FasterWhisperRecognizer(stt, cfg.language, cfg.resolve(stt.model_dir))
    raise ValueError(f"Неизвестный движок распознавания: {backend}")
