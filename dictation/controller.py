"""Оркестратор диктовки (одинаковый для Windows, macOS и мобильного моста).

  хоткей / кнопка HUD / телефон
        │
  AudioCapture (local: микрофон ПК | mobile: PCM со смартфона) ─ VAD ─▶ очередь
        │                                     быстрые кнопки/макросы телефона ─▶ очередь
  stt-worker: Whisper (MLX или faster-whisper) → команды → форматирование → вставка

Режимы (config.json → stt.mode):
  accurate — только Whisper: текст после паузы (живой ввод — по согласованию гипотез);
  instant  — Vosk прямо в потоке звука: слова печатаются во время речи на любом компьютере,
             Whisper не загружается вообще;
  hybrid   — как instant, а законченная фраза потом уточняется Whisper (если компьютер успевает).

События (статус, текст, уровень, источник, запись) рассылаются всем «приёмникам»:
мосту в Qt-интерфейс (UiBridge) и мобильному серверу.
"""
from __future__ import annotations

import copy
import logging
import queue
import threading
import time
from collections import deque
from enum import Enum
from typing import Optional

from .audio_capture import AudioCapture
from .commands import QUICK_COMMANDS, Action, ActionType, CommandParser, load_macros, remove_fillers
from .config import AppConfig
from .draft import DraftLedger
from .formatter import Formatter, Op
from .live_insert import LiveSession, reconcile
from .llm_corrector import LocalLLMCorrector
from .numbers import normalize_numbers
from .platforms.base import PlatformAPI
from .postprocessor import PostProcessor
from .stt_engine import create_recognizer
from .stt_vosk import VoskStream, is_vosk_installed, vosk_dir
from .text_inserter import TextInserter
from .vocabulary import build_initial_prompt, corrections_path, load_vocabularies

log = logging.getLogger(__name__)

_TEXTLIKE = (ActionType.TEXT, ActionType.PUNCT, ActionType.NEWLINE)
DRAFT_MODES = ("instant", "hybrid")


def resolve_mode(cfg: AppConfig) -> str:
    mode = cfg.stt.mode
    if mode in DRAFT_MODES or mode == "accurate":
        return mode
    return "instant" if is_vosk_installed(cfg) else "accurate"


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
        self._preview_thread = threading.Thread(target=self._preview_loop, name="live-preview", daemon=True)
        self._stt_lock = threading.Lock()       # один вызов движка за раз; предпросмотр уступает финалу
        self._live = LiveSession()              # живой ввод текущей фразы
        self._rtf: Optional[float] = None       # время распознавания / длительность речи (сглаженное)
        self._slow = False                      # компьютер не успевает — предпросмотр и живой ввод выключены
        self._backlog_warned = 0.0

        self.recent_texts: deque = deque(maxlen=15)

        # --- мгновенный ввод (Vosk) ---
        self.mode = resolve_mode(cfg)
        self.vosk: Optional[VoskStream] = None
        self._whisper_ready = self.mode == "accurate"
        self._fix_enabled = self.mode == "hybrid"
        self._draft_q: queue.Queue = queue.Queue()
        self._draft_ids: frozenset = frozenset()
        self._seg_counter = 0
        self._ledger = DraftLedger(self._draft_render, self._draft_formatter, self._draft_commit, self._draft_type)
        if self.mode in DRAFT_MODES:
            self.vosk = VoskStream(vosk_dir(cfg), cfg.audio.sample_rate)
            self.audio.on_frame = self._on_frame
            self.audio.on_reset = self._on_vosk_reset
            self.audio.on_flush = self._on_vosk_flush
        self._typist = threading.Thread(target=self._typist_loop, name="draft-typist", daemon=True)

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
        if name == "preview" and args and args[0] and hasattr(self, "recent_texts"):
            self.recent_texts.append(args[0])         # для окна «Мои исправления»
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
        t0 = time.perf_counter()
        try:
            if self.vosk is not None:
                try:
                    self.vosk.load()
                    log.info("Мгновенный движок Vosk загружен за %.1f с (режим %s)", time.perf_counter() - t0, self.mode)
                except Exception as exc:  # noqa: BLE001
                    log.exception("Vosk не загружен")
                    self._emit("error", f"Мгновенный ввод недоступен ({exc}) — работаю в точном режиме.")
                    self.vosk = None
                    self.audio.on_frame = self.audio.on_reset = self.audio.on_flush = None
                    self.mode, self._fix_enabled = "accurate", False
            if self.mode == "accurate":
                self.recognizer.load()
                self._whisper_ready = True
                log.info("Модель загружена за %.1f с (%s)", time.perf_counter() - t0,
                         getattr(self.recognizer, "device_info", ""))
            self.load_profile(self._profile)
            self._worker.start()
            self._typist.start()
            self._preview_thread.start()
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
        if self.mode == "hybrid":                     # точная модель догружается, ввод уже работает
            try:
                t1 = time.perf_counter()
                self.recognizer.load()
                self._whisper_ready = True
                log.info("Whisper для исправлений загружен за %.1f с", time.perf_counter() - t1)
            except Exception as exc:  # noqa: BLE001
                log.exception("Whisper не загружен")
                self._fix_enabled = False
                self._emit("error", f"Исправление Whisper недоступно ({exc}). Мгновенный ввод работает.")

    def shutdown(self) -> None:
        self._stop_event.set()
        self._queue.put(None)
        self._draft_q.put(None)
        self.hotkeys.stop()
        self.audio.shutdown()
        self.recognizer.close()
        log.info("Приложение остановлено")

    # --- профили -------------------------------------------------------------------------
    def load_profile(self, name: str) -> None:
        prof = self.cfg.profiles[name]
        mine = corrections_path(self.cfg)
        vocab = load_vocabularies([*(self.cfg.resolve(p) for p in prof.vocabularies), *([mine] if mine.exists() else [])])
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
                               fuzzy_threshold=tcfg.macro_fuzzy_threshold,
                               remove_fillers=tcfg.remove_fillers, extra_fillers=tcfg.extra_fillers)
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
        with self._live.lock:
            stale = self._live.committed and not self._live.closed
        if stale:
            self._live_keep()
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
        self._emit("partial", "")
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
            if not self.platform.can_insert():
                self._hold(text, self._insert_blocker() or "")
                return
            threading.Thread(target=self.inserter.execute, args=([Op("text", text)],), daemon=True).start()

    # --- конвейер ------------------------------------------------------------------------
    def _on_level(self, value: float) -> None:
        self._emit("level", value)

    def _on_segment(self, audio) -> None:
        if self.vosk is not None:
            self._draft_segment(audio)
            return
        self._emit("partial", "")                     # фраза закончена — предпросмотр сменится итогом
        with self._live.lock:
            self._live.closed = True                  # больше не печатаем — ждём окончательный текст
            target = self._live.target if self._live.committed else self.platform.get_focus_target()
        self._enqueue(("audio", audio, target))

    PREVIEW_INTERVAL_S = 0.45                 # минимум; фактически — с учётом скорости движка
    PREVIEW_MIN_AUDIO_S = 0.5
    PREVIEW_MAX_AUDIO_S = 12.0

    def _preview_loop(self) -> None:
        """Пока врач говорит, раз в ~1 с распознаёт начатую фразу и показывает текст (без вставки).
        Работает только когда движок свободен — итоговое распознавание всегда в приоритете."""
        sr = self.cfg.audio.sample_rate
        last_len = 0
        wait_s = self.PREVIEW_INTERVAL_S
        while not self._stop_event.wait(wait_s):
            wait_s = self.PREVIEW_INTERVAL_S
            enabled = ((self.cfg.ui.live_preview or self.cfg.ui.live_insert) and not self._slow
                       and self.mode == "accurate")
            if not enabled or self._mode is None or self._pending:
                last_len = 0
                continue
            audio = self.audio.current_phrase()
            if audio is None or len(audio) < self.PREVIEW_MIN_AUDIO_S * sr or len(audio) == last_len:
                continue
            if not self._stt_lock.acquire(blocking=False):
                continue
            try:
                with self._lock:
                    prompt = self._prompt
                t0 = time.perf_counter()
                text = self.recognizer.transcribe(audio[-int(self.PREVIEW_MAX_AUDIO_S * sr):], prompt, fast=True)
                # медленный компьютер — реже, быстрый — чаще (не больше ~70% времени на предпросмотр)
                wait_s = max(self.PREVIEW_INTERVAL_S, (time.perf_counter() - t0) * 0.45)
            except Exception:
                log.debug("Ошибка предпросмотра", exc_info=True)
                continue
            finally:
                self._stt_lock.release()
            if len(audio) < last_len:                 # началась новая фраза
                with self._live.lock:
                    stale = self._live.committed and not self._live.closed
                if stale:
                    self._live_keep()
                else:
                    with self._live.lock:
                        if not self._live.committed:
                            self._live.reset()
            last_len = len(audio)
            if self._mode is not None and not self._pending:
                shown = remove_fillers(text, self.cfg.text.extra_fillers) if self.cfg.text.remove_fillers else text
                if shown and self.cfg.ui.live_preview:
                    self._emit("partial", shown)
                if self.cfg.ui.live_insert and text:
                    self._live_commit(text)

    def _enqueue_actions(self, actions: list) -> None:
        if self._loading or self._error:
            return
        if self.vosk is not None:
            self._draft_q.put(("actions", actions))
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
            if kind == "fix":
                self._run_fix(payload, target)
                continue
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

    def _track_speed(self, elapsed: float, dur: float) -> None:
        """Если распознавание медленнее речи, очередь растёт бесконечно (текст через минуты).
        Тогда отключаем предпросмотр/живой ввод (они распознают фразу повторно) и подсказываем, что делать."""
        if dur < 1.0:
            return
        rtf = elapsed / dur
        self._rtf = rtf if self._rtf is None else 0.6 * self._rtf + 0.4 * rtf
        if not self._slow and self._rtf > 0.7 and (self.cfg.ui.live_preview or self.cfg.ui.live_insert):
            self._slow = True
            log.warning("Распознавание медленное (%.1f с на 1 с речи) — предпросмотр и живой ввод отключены", self._rtf)
            self._emit("error", f"Компьютер распознаёт медленно ({self._rtf:.1f} с на 1 с речи). Живой ввод "
                                "отключён, текст будет появляться после пауз. Быстрее: ⋯ → Диагностика и модель — "
                                "программа подберёт модель под этот компьютер.")
        if self._pending >= 4 and time.monotonic() - self._backlog_warned > 60:
            self._backlog_warned = time.monotonic()
            self._emit("error", f"Распознавание не успевает: в очереди {self._pending} фраз. Делайте паузы "
                                "или выберите модель поменьше (⋯ → Диагностика и модель).")

    def _render_live(self, text: str) -> str:
        """Как будет выглядеть гипотеза в поле: те же команды и форматирование, но без изменения
        состояния форматтера. Учитываются только текст, знаки и переносы до первой клавиши/макроса."""
        with self._lock:
            parser, formatter = self._parser, self._formatter
        lead = []
        for a in parser.parse(text):
            if a.type not in (ActionType.TEXT, ActionType.PUNCT, ActionType.NEWLINE):
                break
            lead.append(a)
        tmp = copy.copy(formatter)
        tmp.corrector = None                          # LLM-корректор — только для окончательного текста
        return "".join(o.value for o in tmp.render(lead) if o.kind == "text")

    def _live_keep(self) -> None:
        """Фраза оборвалась без окончательного текста: напечатанное оставляем как есть,
        а форматтер «узнаёт», чем закончился текст в поле (пробелы, заглавные)."""
        with self._live.lock:
            committed = self._live.committed
            self._live.reset()
        if committed:
            with self._lock:
                self._formatter.last_char = committed[-1]
                self._formatter.capitalize_next = committed.rstrip(" ").endswith((".", "!", "?", "\n"))

    def _insert_blocker(self) -> Optional[str]:
        """Почему текст сейчас нельзя вставить (None — можно)."""
        if not self.platform.can_insert():
            self._emit("permission_needed", "accessibility")
            return ("Нет разрешения «Универсальный доступ» — macOS не даёт вставлять текст. Включите MedDictate "
                    "в Системных настройках → Конфиденциальность → Универсальный доступ (после обновления — "
                    "удалите и добавьте заново). Текст сохранён: кнопка ⤓.")
        if self.platform.is_self_focused():
            return ("Курсор не в поле для текста (активно окно MedDictate). Щёлкните в Word/МИС — "
                    "сохранённый текст вставит кнопка ⤓.")
        return None

    def _hold(self, text: str, reason: str) -> None:
        if not text:
            return
        with self._lock:
            self._held_text = (self._held_text or "") + text
        log.warning("Текст не вставлен (%d симв.): %s", len(text), reason.split(".")[0])
        self._emit("held", True)
        self._emit("error", reason)

    def _live_commit(self, hypothesis: str) -> None:
        if self._insert_blocker() is not None:
            return                                    # при живом вводе молча ждём — причину покажет итог фразы
        try:
            rendered = self._render_live(hypothesis)
        except Exception:
            log.debug("Живой ввод: ошибка форматирования", exc_info=True)
            return
        with self._live.lock:
            if self._pending or self._mode is None:
                return
            delta = self._live.next_delta(rendered)
            if not delta:
                return
            current = self.platform.get_focus_target()
            if self._live.target is None:
                self._live.target = current
            elif not self.platform.same_target(self._live.target, current):
                self._live.disabled = True            # окно сменилось — дальше не печатаем
                return
            self.platform.ensure_focus(self._live.target)
            self.inserter.execute([Op("text", delta)])
            self._live.committed += delta
            log.debug("Живой ввод: +%d симв. (всего %d)", len(delta), len(self._live.committed))

    def _process_audio(self, audio, target) -> None:
        with self._lock:
            prompt, hotwords = self._prompt, self._hotwords
        t0 = time.perf_counter()
        with self._stt_lock:
            text = self.recognizer.transcribe(audio, prompt, hotwords)
        text = normalize_numbers(text)                # «5 целых 2» → «5,2»
        elapsed = time.perf_counter() - t0
        dur = len(audio) / self.cfg.audio.sample_rate
        self._track_speed(elapsed, dur)
        if self.cfg.privacy.log_transcripts:
            log.info("STT %.2f с (аудио %.1f с, %s): %s", elapsed, dur, self._source, text)
        else:
            log.info("STT %.2f с (аудио %.1f с, %s) → %d симв.", elapsed, dur, self._source, len(text))
        with self._lock:
            actions = self._parser.parse(text) if text else []
        self._apply(actions, target, live=True)

    def _apply(self, actions: list, target, live: bool = False) -> None:
        with self._lock:
            ops = self._formatter.render(actions)
        controls = [o for o in ops if o.kind == "control"]
        ops = [o for o in ops if o.kind != "control"]
        if live:
            with self._live.lock:
                committed = self._live.committed
                self._live.reset()
            if committed and not actions:
                # окончательное распознавание пустое — напечатанное врач уже видел, не стираем
                with self._lock:
                    self._formatter.last_char = committed[-1]
                    self._formatter.capitalize_next = committed.rstrip(" ").endswith((".", "!", "?", "\n"))
                return
            if committed:
                current = self.platform.get_focus_target()
                if self.platform.same_target(target, current):
                    ops = reconcile(committed, ops)   # стереть расхождение и допечатать хвост
                    if ops:
                        self.platform.ensure_focus(target)
                        self.inserter.execute(ops)
                    if self.cfg.privacy.show_preview:
                        tail = "".join(o.value for o in ops if o.kind == "text")
                        self._emit("preview", (committed + tail).strip())
                    for c in controls:
                        if c.value == "stop":
                            self._stop()
                    return
                # окно сменилось: уже напечатанное не трогаем, остаток — в «задержанный» текст
        blocker = self._insert_blocker() if ops else None
        if ops and blocker:
            self._hold("".join(o.value for o in ops if o.kind == "text"), blocker)
        elif ops:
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
                log.info("Вставлено %d симв.", sum(len(o.value) for o in ops if o.kind == "text"))
        preview = "".join(o.value for o in ops if o.kind == "text").strip()
        if preview and self.cfg.privacy.show_preview:
            self._emit("preview", preview)
        for c in controls:
            if c.value == "stop":
                self._stop()

    # --- мгновенный ввод (Vosk) -----------------------------------------------------------
    # Поток звука: кадры → Vosk → события в очередь печатника. Печатник — единственный поток,
    # который печатает черновик и правит журнал (DraftLedger), поэтому замки не нужны.
    def _on_frame(self, frame) -> None:
        text = self.vosk.accept(frame.tobytes())
        if text is not None:
            self._draft_q.put(("partial", text))

    def _on_vosk_reset(self) -> None:
        self.vosk.reset()
        self._draft_q.put(("freeze",))

    def _on_vosk_flush(self) -> None:
        text = self.vosk.finish()
        if text:
            self._seg_counter += 1
            self._draft_q.put(("final", self._seg_counter, text))

    def _draft_segment(self, audio) -> None:
        text = self.vosk.finish()
        self._seg_counter += 1
        sid = self._seg_counter
        self._draft_q.put(("final", sid, text))
        if text and self._fix_enabled:
            self._queue.put(("fix", audio, sid))

    def _run_fix(self, audio, sid: int) -> None:
        """Точный текст Whisper для уже напечатанной фразы (режим hybrid)."""
        if not (self._fix_enabled and self._whisper_ready):
            return
        if sid <= self._draft_last_final and sid not in self._draft_ids:
            return                                    # фраза уже «заморожена» — исправлять поздно
        if self._queue.qsize() > 1:
            return                                    # не успеваем: пропускаем, ввод не задерживаем
        with self._lock:
            prompt, hotwords = self._prompt, self._hotwords
        t0 = time.perf_counter()
        try:
            with self._stt_lock:
                text = self.recognizer.transcribe(audio, prompt, hotwords)
        except Exception:
            log.exception("Ошибка исправления Whisper")
            return
        elapsed, dur = time.perf_counter() - t0, len(audio) / self.cfg.audio.sample_rate
        log.info("Исправление Whisper %.2f с (аудио %.1f с)", elapsed, dur)
        if dur >= 1.0:
            rtf = elapsed / dur
            self._rtf = rtf if self._rtf is None else 0.6 * self._rtf + 0.4 * rtf
            if self._rtf > 1.0:
                self._fix_enabled = False
                log.warning("Исправление Whisper отключено: %.1f с на 1 с речи", self._rtf)
                self._emit("error", "Компьютер не успевает уточнять текст моделью Whisper — уточнение отключено. "
                                    "Мгновенный ввод продолжает работать.")
        self._draft_q.put(("fix", sid, text))

    _draft_last_final = 0

    def _typist_loop(self) -> None:
        while not self._stop_event.is_set():
            ev = self._draft_q.get()
            if ev is None:
                return
            batch = [ev]
            while True:
                try:
                    batch.append(self._draft_q.get_nowait())
                except queue.Empty:
                    break
            for i, e in enumerate(batch):
                if e is None:
                    return
                if e[0] == "partial" and any(x is not None and x[0] in ("partial", "final", "freeze")
                                             for x in batch[i + 1:]):
                    continue                          # устаревшая гипотеза — печатаем только свежую
                try:
                    self._draft_event(e)
                except Exception:
                    log.exception("Ошибка мгновенного ввода")
            self._draft_ids = frozenset(s.sid for s in self._ledger.segs if s.final)

    def _clean(self, text: str) -> str:
        text = normalize_numbers(text or "")
        if self.cfg.text.remove_fillers:
            text = remove_fillers(text, self.cfg.text.extra_fillers)
        return text.strip()

    def _draft_event(self, ev: tuple) -> None:
        kind, ledger = ev[0], self._ledger
        if kind == "freeze":
            ledger.freeze_all()
        elif kind == "actions":
            ledger.freeze_all()
            self._apply(ev[1], self.platform.get_focus_target())
        elif kind == "partial":
            text = self._clean(ev[1])
            if self.cfg.ui.live_preview:
                self._emit("partial", text)
            ledger.partial(text)
            if self.cfg.ui.live_insert:
                self._draft_sync()
        elif kind == "final":
            sid, text = ev[1], self._clean(ev[2])
            self._draft_last_final = sid
            self._emit("partial", "")
            with self._lock:
                actions = self._parser.parse(text) if text else []
            if any(a.type not in _TEXTLIKE for a in actions):
                # команда (удалить слово, отменить, макрос, стоп): черновик фразы стираем, выполняем как обычно
                ledger.drop_partial()
                self._draft_sync(final=True)
                ledger.freeze_all()
                self._apply(actions, self.platform.get_focus_target())
                return
            ledger.finalize(sid, text)
            self._draft_sync(final=True)
            if text:
                if self.cfg.privacy.show_preview:
                    self._emit("preview", self._draft_render(self._draft_formatter(), text).strip())
                if self.cfg.privacy.log_transcripts:
                    log.info("Мгновенно (%s): %s", self._source, text)
                else:
                    log.info("Мгновенно (%s): фраза %d симв.", self._source, len(text))
        elif kind == "fix":
            sid, text = ev[1], self._clean(ev[2])
            old = next((s.text for s in ledger.segs if s.sid == sid and s.final), None)
            if old is None or not text or old == text:
                return
            with self._lock:
                actions = self._parser.parse(text)
            if any(a.type not in _TEXTLIKE for a in actions):
                return                                # Whisper услышал команду — черновик не трогаем
            ledger.fix(sid, text)
            if not self._draft_sync(limit=True):
                ledger.fix(sid, old)                  # правка слишком большая или окно сменилось
            elif self.cfg.privacy.show_preview:
                self._emit("preview", self._draft_render(self._draft_formatter(), text).strip())

    def _draft_sync(self, final: bool = False, limit: bool = False) -> bool:
        ledger = self._ledger
        blocked = not self.platform.can_insert() or self.platform.is_self_focused()
        if blocked:
            if final:
                pending = ledger.pending_text()
                ledger.freeze_all()
                if pending.strip():
                    self._hold(pending, self._insert_blocker() or "Текст не вставлен. Кнопка ⤓ вставит его.")
            return False
        current = self.platform.get_focus_target()
        if not ledger.typed:
            ledger.target = current
        elif not self.platform.same_target(ledger.target, current):
            if limit:
                return False
            ledger.freeze_all(keep_last=True)         # врач перешёл в другое окно: старое не трогаем
            ledger.target = current
        return ledger.sync(limit_backspaces=limit)

    def _draft_render(self, fmt, text: str) -> str:
        with self._lock:
            parser = self._parser
        lead = []
        for a in parser.parse(text):
            if a.type not in _TEXTLIKE:
                break
            lead.append(a)
        return "".join(o.value for o in fmt.render(lead) if o.kind == "text")

    def _draft_formatter(self):
        with self._lock:
            fmt = copy.copy(self._formatter)
        fmt.corrector = None
        return fmt

    def _draft_commit(self, text: str) -> None:
        with self._lock:
            fmt = self._formatter
            corrector, fmt.corrector = fmt.corrector, None
            try:
                self._draft_render(fmt, text)
            finally:
                fmt.corrector = corrector

    def _draft_type(self, ops: list) -> None:
        if self._ledger.target is not None:
            self.platform.ensure_focus(self._ledger.target)
        self.inserter.execute_draft(ops)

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
