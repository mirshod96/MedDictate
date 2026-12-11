"""Интерфейс платформенного слоя: всё, что зависит от ОС, собрано здесь.

Ядро (VAD, Whisper, команды, форматирование, мобильный мост) ничего не знает об ОС
и обращается только к методам PlatformAPI.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)


@dataclass
class PermissionIssue:
    kind: str      # accessibility | microphone | input_monitoring
    title: str
    hint: str


class PlatformAPI:
    name = "generic"

    # --- фокус / целевое окно ------------------------------------------------------------
    def get_focus_target(self) -> Optional[Any]:
        """Идентификатор окна, куда сейчас вводится текст (None — неизвестно)."""
        return None

    def same_target(self, a: Optional[Any], b: Optional[Any]) -> bool:
        return a is None or b is None or a == b

    def ensure_focus(self, target: Optional[Any]) -> None:
        """Вернуть фокус целевому окну, если его перехватило наше приложение."""

    def can_insert(self) -> bool:
        """Есть ли у программы право посылать нажатия клавиш (macOS: «Универсальный доступ»)."""
        return True

    def is_self_focused(self) -> bool:
        """Активно окно самого MedDictate (QR, настройки) и другого окна для вставки не известно."""
        return False

    # --- ввод ----------------------------------------------------------------------------
    def wait_modifiers_released(self, timeout: float = 1.5) -> None: ...

    def paste_text(self, text: str, cfg) -> None:
        raise NotImplementedError

    def type_text(self, text: str, cfg) -> None:
        raise NotImplementedError

    def send_key(self, name: str) -> None:
        """name — логическое имя (delete_word, undo, enter, shift+enter) или сочетание клавиш."""
        raise NotImplementedError

    def type_draft(self, text: str, cfg) -> None:
        """Мгновенный ввод: короткие куски текста по ходу речи — без буфера обмена."""
        self.type_text(text, cfg)

    def send_backspaces(self, n: int) -> None:
        import time
        for _ in range(n):
            self.send_key("backspace")
            time.sleep(0.004)

    # --- горячие клавиши -----------------------------------------------------------------
    def create_hotkeys(self, cfg, *, on_ptt_down: Callable, on_ptt_up: Callable,
                       on_toggle: Callable, on_pause: Callable):
        raise NotImplementedError

    # --- права доступа -------------------------------------------------------------------
    def check_permissions(self, request: bool = False) -> list:
        return []

    def open_settings(self, kind: str) -> None: ...

    # --- UI ------------------------------------------------------------------------------
    def prepare_app(self, qapp, hide_dock_icon: bool) -> None: ...

    def prepare_hud(self, widget) -> None: ...

    def bring_to_front(self) -> None:
        """Показать диалоги поверх других окон (у приложения строки меню нет своего окна в фокусе)."""


class SerialDispatcher:
    """Выполняет обработчики горячих клавиш по одному и вне потока перехвата клавиатуры.

    Хук клавиатуры (особенно CGEventTap на macOS) нельзя задерживать: система отключает
    «медленный» перехватчик. Порядок событий (нажатие → отпускание) сохраняется.
    """

    def __init__(self, name: str):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)

    def __call__(self, fn: Callable) -> None:
        self._pool.submit(self._safe, fn)

    @staticmethod
    def _safe(fn: Callable) -> None:
        try:
            fn()
        except Exception:
            log.exception("Ошибка обработчика горячей клавиши")

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


class HotkeyBase:
    def __init__(self, cfg, *, on_ptt_down, on_ptt_up, on_toggle, on_pause):
        self.cfg = cfg
        self.on_ptt_down, self.on_ptt_up = on_ptt_down, on_ptt_up
        self.on_toggle, self.on_pause = on_toggle, on_pause
        self._dispatch = SerialDispatcher("hotkey")
        self._held = False
        self._lock = threading.Lock()

    def _ptt(self, down: bool) -> bool:
        """Фильтр автоповтора: True, если состояние реально изменилось."""
        with self._lock:
            if down == self._held:
                return False
            self._held = down
        self._dispatch(self.on_ptt_down if down else self.on_ptt_up)
        return True

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        self._dispatch.shutdown()
