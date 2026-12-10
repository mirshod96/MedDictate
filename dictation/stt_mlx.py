"""Распознавание на Apple Silicon через mlx-whisper (Apple MLX: Metal GPU и общая память).

Все обращения к MLX — загрузка, прогрев и инференс — идут в одном выделенном потоке.
У MLX потоки Metal привязаны к потоку ОС: массив, созданный в одном потоке, может
не работать в другом. Остальные потоки (GUI, VAD, мобильный сервер) ставят задания
в очередь и ждут результат через Future, поэтому HUD и меню не подвисают.
"""
from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Optional

import numpy as np

from .config import STTConfig
from .stt_engine import SAMPLE_RATE, BaseRecognizer

log = logging.getLogger(__name__)


class MLXRecognizer(BaseRecognizer):
    def __init__(self, cfg: STTConfig, language: str):
        super().__init__(cfg, language)
        ref = Path(cfg.mlx_model).expanduser()
        self._ref = str(ref) if ref.is_dir() else cfg.mlx_model
        self._loaded = False
        self._tokenizer = None
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="mlx-inference", daemon=True)
        self._thread.start()

    # --- выделенный поток MLX ------------------------------------------------------------
    def _run(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                break
            fut, fn, args = job
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 — передаём в вызывающий поток
                fut.set_exception(exc)

    def _call(self, fn, *args):
        fut: Future = Future()
        self._jobs.put((fut, fn, args))
        return fut.result()

    def close(self) -> None:
        self._jobs.put(None)

    # --- API -----------------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self._loaded

    def load(self) -> None:
        self._call(self._load_impl)

    def transcribe(self, audio: np.ndarray, initial_prompt: Optional[str] = None,
                   hotwords: Optional[str] = None, fast: bool = False) -> str:
        # hotwords в mlx-whisper не поддерживаются — термины передаются через initial_prompt
        return self._call(self._transcribe_impl, audio, initial_prompt, fast)

    def count_tokens(self, text: str) -> int:
        if self._tokenizer is not None:
            try:
                return len(self._tokenizer.encode(text))
            except Exception:
                pass
        return super().count_tokens(text)

    # --- реализация (только в потоке mlx-inference) --------------------------------------
    def _load_impl(self) -> None:
        import mlx.core as mx
        log.info("MLX: загрузка %s (устройство %s)…", self._ref, mx.default_device())
        # первый вызов загружает веса (кэш ModelHolder) и компилирует Metal-ядра
        self._transcribe_impl(np.zeros(SAMPLE_RATE // 2, dtype=np.int16), None)
        try:
            from mlx_whisper.tokenizer import get_tokenizer
            self._tokenizer = get_tokenizer(multilingual=True)
        except Exception:
            log.debug("Токенизатор MLX недоступен — лимит initial_prompt оценивается по символам")
        self.device_info = f"{self._ref.split('/')[-1]} · MLX/{mx.default_device()}"
        self._loaded = True
        log.info("Модель готова: %s", self.device_info)

    def _transcribe_impl(self, audio: np.ndarray, initial_prompt: Optional[str], fast: bool = False) -> str:
        import mlx_whisper
        result = mlx_whisper.transcribe(
            self.to_float(audio),
            path_or_hf_repo=self._ref,
            language=self.language,
            initial_prompt=initial_prompt or None,
            condition_on_previous_text=False,
            temperature=(0.0,) if fast else (0.0, 0.2, 0.4),
            no_speech_threshold=self.cfg.no_speech_threshold,
            logprob_threshold=self.cfg.log_prob_threshold,
            word_timestamps=False,
            verbose=None,
            fp16=True,
        )
        parts = []
        for seg in result.get("segments", []):
            if not self.accept_segment(seg.get("no_speech_prob", 0.0), seg.get("avg_logprob", 0.0)):
                continue
            text = (seg.get("text") or "").strip()
            if text and not self.is_hallucination(text, initial_prompt):
                parts.append(text)
        return " ".join(parts).strip()
