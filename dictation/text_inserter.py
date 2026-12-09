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
