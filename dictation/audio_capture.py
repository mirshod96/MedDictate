"""Захват звука и нарезка на фразы детектором речи (VAD).

Источники:
  local  — микрофон ПК (sounddevice);
  mobile — PCM 16 кГц / 16 бит / моно со смартфона, который передаёт feed() мобильного моста.
Оба источника попадают в одну очередь и один сегментатор. Дальше по конвейеру
(Whisper, команды, вставка) не важно, откуда пришёл звук.

Аудио обрабатывается только в памяти: на диск ничего не пишется.
"""
from __future__ import annotations

import logging
import queue
import threading
from collections import deque
import math
from typing import Callable, Optional

import numpy as np

from .config import AudioConfig

log = logging.getLogger(__name__)

_FLUSH = object()
_RESET = object()
_STOP = object()


class VadSegmenter:
    """Классическая схема webrtcvad: предзапись → триггер по доле речевых кадров → конец по паузе."""

    def __init__(self, cfg: AudioConfig):
        self.sr = cfg.sample_rate
        self.frame_samples = int(self.sr * cfg.frame_ms / 1000)
        self._vad = None
        if cfg.vad_backend == "webrtc":
            try:
                import webrtcvad
                self._vad = webrtcvad.Vad(int(cfg.vad_aggressiveness))
            except ImportError:
                log.warning("webrtcvad не установлен — используется порог громкости (energy)")
        self._energy_thr = cfg.energy_threshold
        fm = cfg.frame_ms
        self._preroll = max(1, cfg.preroll_ms // fm)
        self._end_silence = max(1, cfg.silence_ms_to_end // fm)
        self._min_speech = max(1, cfg.min_speech_ms // fm)
        self._max_frames = max(1, int(cfg.max_segment_s * 1000 / fm))
        self.reset()

    def reset(self) -> None:
        self._ring: deque = deque(maxlen=self._preroll)
        self._frames: list = []
        self._triggered = False
        self._silence = 0
        self._voiced = 0

    def is_speech(self, frame: np.ndarray) -> bool:
        if self._vad is not None:
            try:
                return self._vad.is_speech(frame.tobytes(), self.sr)
            except Exception:  # неподдерживаемый размер кадра и т.п.
                pass
        x = frame.astype(np.float32) / 32768.0
        return float(np.sqrt(np.mean(x * x))) > self._energy_thr

    def push(self, frame: np.ndarray) -> Optional[np.ndarray]:
        speech = self.is_speech(frame)
        if not self._triggered:
            self._ring.append((frame, speech))
            voiced = sum(1 for _, s in self._ring if s)
            if voiced >= 0.6 * self._ring.maxlen:
                self._triggered = True
                self._frames = [f for f, _ in self._ring]
                self._voiced = voiced
                self._silence = 0
                self._ring.clear()
            return None
        self._frames.append(frame)
        if speech:
            self._voiced += 1
            self._silence = 0
        else:
            self._silence += 1
        if self._silence >= self._end_silence or len(self._frames) >= self._max_frames:
            return self._emit()
        return None

    def snapshot(self) -> Optional[np.ndarray]:
        """Звук начатой, но ещё не законченной фразы (для предпросмотра). Безопасно из другого потока."""
        if not self._triggered:
            return None
        frames = list(self._frames)
        return np.concatenate(frames) if frames else None

    def flush(self) -> Optional[np.ndarray]:
        if not self._triggered:
            voiced = sum(1 for _, s in self._ring if s)
            self._frames = [f for f, _ in self._ring]
            self._voiced = voiced
        return self._emit()

    def _emit(self) -> Optional[np.ndarray]:
        frames, voiced = self._frames, self._voiced
        self.reset()
        if not frames or voiced < self._min_speech:
            return None
        return np.concatenate(frames)


def level_from_rms(rms: float) -> float:
    """RMS → 0..1 для индикатора (шкала −60…0 дБFS)."""
    db = 20.0 * math.log10(max(rms, 1e-9))
    return min(1.0, max(0.0, (db + 60.0) / 60.0))


class AudioCapture:
    LEVEL_EVERY_FRAMES = 3   # ~90 мс между обновлениями индикатора

    def __init__(self, cfg: AudioConfig, on_segment: Callable[[np.ndarray], None],
                 on_level: Optional[Callable[[float], None]] = None):
        self.cfg = cfg
        self.on_segment = on_segment
        self.on_level = on_level
        # мгновенный движок: каждый кадр (до VAD), начало записи, конец записи — в потоке обработки звука
        self.on_frame: Optional[Callable[[np.ndarray], None]] = None
        self.on_reset: Optional[Callable[[], None]] = None
        self.on_flush: Optional[Callable[[], None]] = None
        self.source = cfg.source if cfg.source in ("local", "mobile") else "local"
        self.segmenter = VadSegmenter(cfg)
        self._q: queue.Queue = queue.Queue(maxsize=4000)
        self._active = False
        self._stream = None
        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None
        self._worker = threading.Thread(target=self._run, name="audio-segmenter", daemon=True)
        self._worker.start()

    # --- управление потоком микрофона -------------------------------------------------
    def open(self) -> None:
        with self._lock:
            if self._stream is not None:
                return
            import sounddevice as sd
            self._stream = sd.InputStream(
                samplerate=self.cfg.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=self.segmenter.frame_samples,
                device=self.cfg.input_device,
                callback=self._callback,
            )
            self._stream.start()
            log.info("Микрофон открыт (%s)", self.cfg.input_device or "устройство по умолчанию")

    def close(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                log.exception("Ошибка при закрытии аудиопотока")
            log.info("Микрофон закрыт")

    def set_source(self, source: str) -> None:
        if source not in ("local", "mobile"):
            raise ValueError(source)
        if self._active:
            self._finish()
        self.source = source
        if source == "mobile":
            self.close()                     # микрофон ПК не нужен — освобождаем
        elif self.cfg.keep_stream_open:
            self.open()

    def start_capture(self) -> None:
        if self._timer is not None:          # не дождались «хвоста» прошлой записи — завершаем её сейчас
            self._timer.cancel()
            self._finish()
        if self.source == "local":
            self.open()
        self._q.put(_RESET)
        self._active = True

    @property
    def active(self) -> bool:
        return self._active

    def current_phrase(self) -> Optional[np.ndarray]:
        return self.segmenter.snapshot() if self._active else None

    def feed(self, samples: np.ndarray) -> bool:
        """PCM int16 со смартфона. Принимается только во время записи с источником «mobile»."""
        if not (self._active and self.source == "mobile"):
            return False
        try:
            self._q.put_nowait(samples.astype(np.int16, copy=False))
            return True
        except queue.Full:
            return False

    def stop_capture(self) -> None:
        tail = self.cfg.ptt_tail_ms / 1000.0
        if tail > 0:
            self._timer = threading.Timer(tail, self._finish)
            self._timer.daemon = True
            self._timer.start()
        else:
            self._finish()

    def _finish(self) -> None:
        self._timer = None
        self._active = False
        self._q.put(_FLUSH)

    def shutdown(self) -> None:
        self._active = False
        self._q.put(_STOP)
        self.close()

    # --- внутреннее ---------------------------------------------------------------------
    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("sounddevice: %s", status)
        if self._active and self.source == "local":
            try:
                self._q.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass

    def _emit(self, segment: np.ndarray) -> None:
        try:
            self.on_segment(segment)
        except Exception:
            log.exception("Ошибка в обработчике аудиосегмента")

    def _hook(self, fn, *args) -> None:
        if fn is not None:
            try:
                fn(*args)
            except Exception:
                log.exception("Ошибка мгновенного распознавания")

    def _level(self, value: float) -> None:
        if self.on_level is not None:
            try:
                self.on_level(value)
            except Exception:
                pass

    def _run(self) -> None:
        n = self.segmenter.frame_samples
        buf = np.zeros(0, dtype=np.int16)
        peak, count = 0.0, 0
        while True:
            item = self._q.get()
            if item is _STOP:
                break
            if item is _RESET:
                self.segmenter.reset()
                buf = np.zeros(0, dtype=np.int16)
                self._hook(self.on_reset)
                continue
            if item is _FLUSH:
                segment = self.segmenter.flush()
                buf = np.zeros(0, dtype=np.int16)
                if segment is not None:
                    self._emit(segment)
                self._hook(self.on_flush)
                self._level(0.0)
                if not self._active and self.source == "local" and not self.cfg.keep_stream_open:
                    self.close()
                continue
            buf = np.concatenate([buf, item]) if buf.size else item
            while buf.size >= n:
                frame, buf = buf[:n], buf[n:]
                x = frame.astype(np.float32) / 32768.0
                peak = max(peak, float(np.sqrt(np.mean(x * x))))
                count += 1
                if count >= self.LEVEL_EVERY_FRAMES:
                    self._level(level_from_rms(peak))
                    peak, count = 0.0, 0
                if self.on_frame is not None:
                    self._hook(self.on_frame, frame)
                segment = self.segmenter.push(frame)
                if segment is not None:
                    self._emit(segment)
