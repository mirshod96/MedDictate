"""Оркестратор диктовки (одинаковый для Windows, macOS и мобильного моста).

  хоткей / кнопка HUD / телефон
        │
  AudioCapture (local: микрофон ПК | mobile: PCM со смартфона) ─ VAD ─▶ очередь
        │                                     быстрые кнопки/макросы телефона ─▶ очередь
  stt-worker: Whisper (MLX или faster-whisper) → команды → форматирование → вставка

События (статус, текст, уровень, источник, запись) рассылаются всем «приёмникам»:
мосту в Qt-интерфейс (UiBridge) и мобильному серверу.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from enum import Enum
from typing import Optional

from .audio_capture import AudioCapture
from .commands import QUICK_COMMANDS, Action, ActionType, CommandParser, load_macros
from .config import AppConfig
from .formatter import Formatter, Op
from .llm_corrector import LocalLLMCorrector
from .platforms.base import PlatformAPI
from .postprocessor import PostProcessor
from .stt_engine import create_recognizer
from .text_inserter import TextInserter
from .vocabulary import build_initial_prompt, load_vocabularies

log = logging.getLogger(__name__)


class Status(str, Enum):
    LOADING = "loading"
    READY = "ready"
    RECORDING = "recording"
    RECOGNIZING = "recognizing"
    PAUSED = "paused"
    ERROR = "error"


class DictationController:
    def __init__(self, cfg: AppConfig, platform: PlatformAPI, sinks=()):
        self.cfg = cfg
        self.platform = platform
        self.recognizer = create_recognizer(cfg)
        self.inserter = TextInserter(cfg.insertion, platform)
        self.audio = AudioCapture(cfg.audio, on_segment=self._on_segment, on_level=self._on_level)
        self.hotkeys = platform.create_hotkeys(cfg.hotkeys, on_ptt_down=self.on_ptt_down, on_ptt_up=self.on_ptt_up,
                                               on_toggle=self.on_toggle, on_pause=self.on_pause)
        self._sinks = list(sinks)
        self._lock = threading.RLock()
        self._queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        self._worker = threading.Thread(target=self._stt_loop, name="stt-worker", daemon=True)

        self._loading = True
        self._error: Optional[str] = None
        self._paused = False
        self._mode: Optional[str] = None        # None | "ptt" | "continuous"
        self._pending = 0
        self._held_text: Optional[str] = None
        self._source = self.audio.source
        self._phone_connected = False
        self._last_status = (Status.LOADING.value, "")

        self._profile = cfg.active_profile
        self._parser: Optional[CommandParser] = None
        self._formatter: Optional[Formatter] = None
        self._macros: list = []
        self._prompt = ""
        self._hotwords = ""

    # --- приёмники событий ---------------------------------------------------------------
    def add_sink(self, sink) -> None:
        self._sinks.append(sink)

    def _emit(self, name: str, *args) -> None:
        for sink in list(self._sinks):
            fn = getattr(sink, name, None)
            if fn is None:
                continue
            try:
                fn(*args)
            except Exception:
                log.exception("Ошибка обработчика события %s", name)

    # --- жизненный цикл ------------------------------------------------------------------
    def start(self) -> None:
        self._emit("profiles", list(self.cfg.profiles), self._profile)
        self._emit("source", self._source)
        self._set_status()
        threading.Thread(target=self._load, name="model-loader", daemon=True).start()

    def _load(self) -> None:
        try:
            self.recognizer.load()
            self.load_profile(self._profile)
            self._worker.start()
        except Exception as exc:
            log.exception("Ошибка загрузки модели")
            self._error = str(exc)
            self._emit("error", f"Ошибка загрузки модели: {exc}")
            self._loading = False
            self._set_status()
            return
        try:
            if self._source == "local" and self.cfg.audio.keep_stream_open:
                self.audio.open()
        except Exception as exc:          # нет микрофона/прав — можно работать со смартфона
            log.exception("Микрофон недоступен")
            self._emit("error", f"Микрофон ПК недоступен ({exc}). Можно диктовать со смартфона.")
        try:
            self.hotkeys.start()
        except Exception as exc:
            log.exception("Горячие клавиши недоступны")
            self._emit("error", f"Горячие клавиши недоступны: {exc}")
        self._loading = False
        self._set_status()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._queue.put(None)
        self.hotkeys.stop()
        self.audio.shutdown()
        self.recognizer.close()
        log.info("Приложение остановлено")

    # --- профили -------------------------------------------------------------------------
    def load_profile(self, name: str) -> None:
        prof = self.cfg.profiles[name]
        vocab = load_vocabularies(self.cfg.resolve(p) for p in prof.vocabularies)
        macros = load_macros(self.cfg.resolve(p) for p in prof.macros)
        tcfg = self.cfg.text
        corrector = None
        if self.cfg.llm.enabled:
            try:
                corrector = LocalLLMCorrector(self.cfg.llm, vocab.prompt_terms)
            except ValueError as exc:
                log.error("%s", exc)
                self._emit("error", str(exc))
        parser = CommandParser(macros, strip_punctuation=tcfg.strip_auto_punctuation,
                               literal_prefix=tcfg.literal_prefix, macro_prefixes=tcfg.macro_prefixes,
                               fuzzy_threshold=tcfg.macro_fuzzy_threshold)
        counter = self.recognizer.count_tokens if self.recognizer.loaded else None
        prompt = build_initial_prompt(prof.prompt_header, vocab.prompt_terms, self.cfg.stt.max_prompt_tokens, counter)
        with self._lock:
            formatter = Formatter(PostProcessor(vocab), auto_capitalize=tcfg.auto_capitalize, corrector=corrector,
                                  trust_text_punctuation=not tcfg.strip_auto_punctuation)
            if self._formatter is not None:
                formatter.last_char = self._formatter.last_char
                formatter.capitalize_next = self._formatter.capitalize_next
            self._formatter, self._parser, self._macros = formatter, parser, macros
            self._prompt, self._hotwords = prompt, ", ".join(vocab.prompt_terms[:40])
            self._profile = name
        log.info("Профиль «%s»: терминов %d, макросов %d, initial_prompt %d симв.",
                 name, len(vocab.prompt_terms), len(macros), len(prompt))
        self._emit("profiles", list(self.cfg.profiles), name)

    def switch_profile(self, name: str) -> None:
        def run():
            try:
                self.load_profile(name)
            except Exception as exc:
                log.exception("Ошибка загрузки профиля")
                self._emit("error", f"Профиль «{name}» не загружен: {exc}")
        threading.Thread(target=run, daemon=True).start()

    # --- источник звука ------------------------------------------------------------------
    @property
    def source(self) -> str:
        return self._source

    def set_source(self, source: str) -> None:
        if source not in ("local", "mobile") or source == self._source:
            return
        self._stop()
        try:
            self.audio.set_source(source)
        except Exception as exc:
            log.exception("Не удалось переключить источник")
            self._emit("error", f"Источник не переключён: {exc}")
            return
        self._source = source
        log.info("Источник звука: %s", "смартфон (Wi-Fi)" if source == "mobile" else "микрофон ПК")
        self._emit("source", source)
        self._set_status()

    # --- запись --------------------------------------------------------------------------
    def _blocked(self) -> bool:
        return self._loading or self._error is not None or self._paused

    def _start(self, mode: str) -> bool:
        with self._lock:
            if self._blocked() or self._mode is not None:
                return False
            self._mode = mode
        try:
            self.audio.start_capture()
        except Exception as exc:
            with self._lock:
                self._mode = None
            log.exception("Не удалось начать запись")
            self._emit("error", f"Запись не началась: {exc}")
            self._set_status()
            return False
        self._emit("recording", True, self._source)
        self._set_status()
        return True

    def _stop(self, only_mode: Optional[str] = None) -> None:
        with self._lock:
            if self._mode is None or (only_mode and self._mode != only_mode):
                return
            self._mode = None
        self.audio.stop_capture()
        self._emit("recording", False, self._source)
        self._set_status()

    def on_ptt_down(self) -> None:
        self._start("ptt")

    def on_ptt_up(self) -> None:
        self._stop("ptt")

    def on_toggle(self) -> None:
        if self._mode == "continuous":
            self._stop()
        elif self._mode is None:
            self._start("continuous")

    def on_pause(self) -> None:
        with self._lock:
            if self._loading or self._error:
                return
            pausing = not self._paused
        if pausing:
            self._stop()
        with self._lock:
            self._paused = pausing
        self._set_status()

    @property
    def recording(self) -> bool:
        return self._mode is not None

    # --- API для мобильного моста --------------------------------------------------------
    def feed_mobile_audio(self, pcm) -> None:
        self.audio.feed(pcm)

    def remote_record(self, on: bool, mode: str = "ptt") -> None:
        if not on:
            self._stop()
            return
        if self._source != "mobile":
            if not self.cfg.mobile.auto_switch_source:
                self._emit("error", "На ПК выбран источник «Микрофон ПК». Переключите его на «Смартфон».")
                return
            self.set_source("mobile")
        self._start("ptt" if mode == "ptt" else "continuous")

    def phone_state(self, connected: bool, info: str = "") -> None:
        self._phone_connected = connected
        self._emit("phone", connected, info)
        if not connected and self._source == "mobile":
            self._stop()

    def quick_commands(self) -> list:
        return [{"id": k, "title": title} for k, (title, _a) in QUICK_COMMANDS.items()]

    def list_macros(self) -> list:
        with self._lock:
            return [{"id": i, "title": m.display_title()} for i, m in enumerate(self._macros)]

    def run_quick_command(self, cmd_id: str) -> None:
        item = QUICK_COMMANDS.get(cmd_id)
        if item:
            self._enqueue_actions([item[1]])

    def run_macro(self, index: int) -> None:
        with self._lock:
            macro = self._macros[index] if 0 <= index < len(self._macros) else None
        if macro:
            self._enqueue_actions([Action(ActionType.MACRO, macro.text, new_line=macro.new_line)])

    def snapshot(self) -> dict:
        status, detail = self._last_status
        return {"status": status, "detail": detail, "profile": self._profile,
                "source": self._source, "recording": self._mode is not None}

    def insert_held(self) -> None:
        with self._lock:
            text, self._held_text = self._held_text, None
        self._emit("held", False)
        if text:
            threading.Thread(target=self.inserter.execute, args=([Op("text", text)],), daemon=True).start()

    # --- конвейер ------------------------------------------------------------------------
    def _on_level(self, value: float) -> None:
        self._emit("level", value)

    def _on_segment(self, audio) -> None:
        self._enqueue(("audio", audio, self.platform.get_focus_target()))

    def _enqueue_actions(self, actions: list) -> None:
        if self._loading or self._error:
            return
        self._enqueue(("actions", actions, self.platform.get_focus_target()))

    def _enqueue(self, item: tuple) -> None:
        with self._lock:
            self._pending += 1
        self._queue.put(item)
        self._set_status()

    def _stt_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            kind, payload, target = item
            try:
                if kind == "audio":
                    self._process_audio(payload, target)
                else:
                    self._apply(payload, target)
            except Exception:
                log.exception("Ошибка обработки фразы")
                self._emit("error", "Ошибка распознавания — подробности в logs/app.log")
            finally:
                with self._lock:
                    self._pending -= 1
                self._set_status()

    def _process_audio(self, audio, target) -> None:
        with self._lock:
            prompt, hotwords = self._prompt, self._hotwords
        t0 = time.perf_counter()
        text = self.recognizer.transcribe(audio, prompt, hotwords)
        elapsed = time.perf_counter() - t0
        dur = len(audio) / self.cfg.audio.sample_rate
        if self.cfg.privacy.log_transcripts:
            log.info("STT %.2f с (аудио %.1f с, %s): %s", elapsed, dur, self._source, text)
        else:
            log.info("STT %.2f с (аудио %.1f с, %s) → %d симв.", elapsed, dur, self._source, len(text))
        if text:
            with self._lock:
                actions = self._parser.parse(text)
            self._apply(actions, target)

    def _apply(self, actions: list, target) -> None:
        with self._lock:
            ops = self._formatter.render(actions)
        controls = [o for o in ops if o.kind == "control"]
        ops = [o for o in ops if o.kind != "control"]
        if ops:
            current = self.platform.get_focus_target()
            if self.cfg.insertion.guard_window_change and not self.platform.same_target(target, current):
                held = "".join(o.value for o in ops if o.kind == "text")
                with self._lock:
                    self._held_text = (self._held_text or "") + held
                self._emit("held", True)
                self._emit("error", "Активное окно сменилось — текст не вставлен. Кнопка ⤓ вставит его в текущее окно.")
            else:
                self.platform.ensure_focus(target)
                self.inserter.execute(ops)
        preview = "".join(o.value for o in ops if o.kind == "text").strip()
        if preview and self.cfg.privacy.show_preview:
            self._emit("preview", preview)
        for c in controls:
            if c.value == "stop":
                self._stop()

    def _set_status(self) -> None:
        with self._lock:
            src = "📱 " if self._source == "mobile" else ""
            if self._loading:
                status, detail = Status.LOADING, ""
            elif self._error:
                status, detail = Status.ERROR, ""
            elif self._paused:
                status, detail = Status.PAUSED, ""
            elif self._mode is not None:
                status = Status.RECORDING
                detail = src + ("PTT" if self._mode == "ptt" else "непрерывно")
                if self._pending:
                    detail += f" · очередь {self._pending}"
            elif self._pending:
                status, detail = Status.RECOGNIZING, src.strip()
            else:
                status, detail = Status.READY, src.strip()
            self._last_status = (status.value, detail)
        self._emit("status", status.value, detail)
