"""Превращает действия парсера в операции вставки: пробелы, заглавные буквы, шаблоны.

Форматтер помнит последний вставленный символ между фразами, чтобы
правильно ставить пробелы и заглавные буквы при продолжении диктовки.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from .commands import ActionType

_NO_SPACE_AFTER = set(" \n\t(«/-")
_NO_SPACE_BEFORE = set(",.;:!?)»%\n")


@dataclass
class Op:
    kind: str   # "text" | "key" | "control"
    value: str


def expand_placeholders(text: str, now: Optional[datetime] = None) -> str:
    now = now or datetime.now()
    date, time_ = now.strftime("%d.%m.%Y"), now.strftime("%H:%M")
    return (text.replace("{дата}", date).replace("{date}", date)
                .replace("{время}", time_).replace("{time}", time_))


def _capitalize(s: str) -> str:
    for i, ch in enumerate(s):
        if ch.isalpha():
            return s[:i] + ch.upper() + s[i + 1:]
    return s


class Formatter:
    def __init__(self, postprocessor=None, *, auto_capitalize: bool = True,
                 corrector=None, trust_text_punctuation: bool = False):
        self.post = postprocessor
        self.corrector = corrector
        self.auto_capitalize = auto_capitalize
        self.trust_text_punctuation = trust_text_punctuation
        self.reset()

    def reset(self) -> None:
        self.last_char = ""          # "" — начало документа/поля
        self.capitalize_next = True

    def _needs_space(self, nxt: str) -> bool:
        return bool(self.last_char) and self.last_char not in _NO_SPACE_AFTER and nxt not in _NO_SPACE_BEFORE

    def render(self, actions: list) -> list:
        ops: list = []

        def emit(s: str) -> None:
            if not s:
                return
            if ops and ops[-1].kind == "text":
                ops[-1].value += s
            else:
                ops.append(Op("text", s))
            self.last_char = s[-1]

        for a in actions:
            if a.type is ActionType.TEXT:
                s = self.post.process(a.value) if self.post else a.value.strip()
                if s and self.corrector is not None:
                    s = self.corrector.correct(s)
                if not s:
                    continue
                if self.capitalize_next and self.auto_capitalize:
                    s = _capitalize(s)
                self.capitalize_next = False
                if self._needs_space(s[0]):
                    s = " " + s
                emit(s)
                if self.trust_text_punctuation and s.rstrip().endswith((".", "!", "?")):
                    self.capitalize_next = True

            elif a.type is ActionType.PUNCT:
                if not (a.value in ".!?" and self.last_char == a.value):   # «мм рт. ст.» + «точка»
                    s = a.value
                    if a.space_before and self.last_char and self.last_char not in " \n\t(«":
                        s = " " + s
                    emit(s)
                if a.capitalize_next:
                    self.capitalize_next = True

            elif a.type is ActionType.NEWLINE:
                emit(a.value)
                self.capitalize_next = True

            elif a.type is ActionType.MACRO:
                s = expand_placeholders(a.value)
                if a.new_line and self.last_char not in ("", "\n"):
                    s = "\n" + s
                elif s and self._needs_space(s[0]):
                    s = " " + s
                emit(s)
                tail = s.rstrip(" ")
                self.capitalize_next = (not tail) or tail.endswith((".", ":", "!", "?", "\n"))

            elif a.type is ActionType.KEY:
                ops.append(Op("key", a.value))
                # после удаления слова курсор стоит после пробела; после отмены — неизвестно
                self.last_char = " " if a.value == "delete_word" else "x"

            elif a.type is ActionType.CONTROL:
                ops.append(Op("control", a.value))
        return ops
