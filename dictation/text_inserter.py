"""Вставка текста в активное окно через платформенный слой (буфер обмена или набор символов)."""
from __future__ import annotations

import logging
import threading
import time

from .config import InsertionConfig
from .platforms.base import PlatformAPI

log = logging.getLogger(__name__)


class TextInserter:
    def __init__(self, cfg: InsertionConfig, platform: PlatformAPI):
        self.cfg = cfg
        self.platform = platform
        self._lock = threading.Lock()

    def execute(self, ops: list) -> None:
        with self._lock:
            # если врач ещё держит модификатор хоткея, Cmd/Ctrl+V превратится в другое сочетание
            self.platform.wait_modifiers_released()
            for op in ops:
                if op.kind == "text":
                    self._insert_text(op.value)
                elif op.kind == "key":
                    self.platform.send_key(op.value)
                    time.sleep(0.004 if op.value == "backspace" else 0.03)   # серия исправлений — быстро

    def execute_draft(self, ops: list) -> None:
        """Мгновенный ввод: набор символов (без буфера обмена — он медленный и мешает врачу),
        стирание пачкой Backspace."""
        with self._lock:
            back = 0
            for op in [*ops, None]:
                if op is not None and op.kind == "key" and op.value == "backspace":
                    back += 1
                    continue
                if back:
                    self.platform.send_backspaces(back)
                    back = 0
                if op is None:
                    break
                if op.kind == "text":
                    self.platform.type_draft(op.value, self.cfg)
                elif op.kind == "key":
                    self.platform.send_key(op.value)

    def _insert_text(self, text: str) -> None:
        if self.cfg.newline_key and "\n" in text:      # веб-формы МИС: перенос — клавишей
            lines = text.split("\n")
            for idx, line in enumerate(lines):
                if line:
                    self._put(line)
                if idx < len(lines) - 1:
                    self.platform.send_key(self.cfg.newline_key)
                    time.sleep(0.02)
        else:
            self._put(text)

    def _put(self, text: str) -> None:
        if self.cfg.method == "type":
            self.platform.type_text(text, self.cfg)
        else:
            self.platform.paste_text(text, self.cfg)
