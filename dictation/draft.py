"""Журнал мгновенного ввода: что уже напечатано в поле и как это исправить.

Мгновенный движок (Vosk) выдаёт гипотезу текущей фразы каждые ~0.1 с, а в режиме
«Мгновенно + исправление» позже приходит точный текст Whisper для уже законченной фразы.
Журнал хранит последние фразы, которые ещё можно поправить, и после каждого события
приводит поле к нужному виду минимальной правкой: общее начало остаётся, расхождение
стирается Backspace и допечатывается.

Чтобы не трогать то, что врач мог уже отредактировать руками, исправлять можно только
последние MAX_FINAL фраз не старше MAX_AGE_S секунд; более старые «замораживаются».
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from .formatter import Op
from .live_insert import reconcile


@dataclass
class Segment:
    sid: int
    text: str                 # сырой текст движка (после чисел и слов-паразитов)
    final: bool
    t: float = field(default_factory=time.monotonic)


class DraftLedger:
    MAX_FINAL = 3
    MAX_AGE_S = 25.0
    MAX_FIX_BACKSPACES = 160

    def __init__(self, render: Callable[[object, str], str], new_formatter: Callable[[], object],
                 commit: Callable[[str], None], type_ops: Callable[[list], None]):
        """render(fmt, text) — отформатировать текст фразы на копии форматтера (меняя её состояние);
        new_formatter() — копия настоящего форматтера; commit(text) — продвинуть настоящий форматтер
        на окончательную фразу; type_ops(ops) — напечатать в поле."""
        self._render, self._new_fmt, self._commit, self._type = render, new_formatter, commit, type_ops
        self.segs: list = []
        self.typed = ""                    # что сейчас стоит в поле от фраз журнала
        self.target = None

    # --- события --------------------------------------------------------------------------
    def partial(self, text: str) -> None:
        if self.segs and not self.segs[-1].final:
            self.segs[-1].text = text
        elif text:
            self.segs.append(Segment(-1, text, False))

    def finalize(self, sid: int, text: str) -> None:
        if self.segs and not self.segs[-1].final:
            seg = self.segs[-1]
            if not text:
                self.segs.pop()
                return
            seg.sid, seg.text, seg.final, seg.t = sid, text, True, time.monotonic()
        elif text:
            self.segs.append(Segment(sid, text, True))

    def fix(self, sid: int, text: str) -> bool:
        for seg in self.segs:
            if seg.sid == sid and seg.final:
                if not text.strip():
                    return False           # Whisper ничего не услышал — черновик оставляем
                seg.text = text
                return True
        return False

    def has(self, sid: int) -> bool:
        return any(s.sid == sid for s in self.segs)

    def drop_partial(self) -> None:
        if self.segs and not self.segs[-1].final:
            self.segs.pop()

    # --- приведение поля к журналу ------------------------------------------------------
    def desired(self) -> tuple:
        fmt = self._new_fmt()
        parts = [self._render(fmt, s.text) for s in self.segs]
        return "".join(parts), parts

    def sync(self, limit_backspaces: bool = False) -> bool:
        """Напечатать разницу. False — правка слишком большая (только при limit_backspaces)."""
        want, parts = self.desired()
        if want == self.typed:
            self._freeze_old(parts)
            return True
        ops = reconcile(self.typed, [Op("text", want)] if want else [])
        backspaces = sum(1 for o in ops if o.kind == "key")
        if limit_backspaces and backspaces > self.MAX_FIX_BACKSPACES:
            return False
        if ops:
            self._type(ops)
        self.typed = want
        self._freeze_old(parts)
        return True

    def pending_text(self) -> str:
        """То, что ещё не напечатано (если печатать сейчас нельзя)."""
        want, _ = self.desired()
        k = 0
        for a, b in zip(self.typed, want):
            if a != b:
                break
            k += 1
        return want[k:]

    def _freeze_old(self, parts: list) -> None:
        now = time.monotonic()
        while self.segs and self.segs[0].final and (
                sum(1 for s in self.segs if s.final) > self.MAX_FINAL or now - self.segs[0].t > self.MAX_AGE_S):
            self._freeze_first(parts)

    def _freeze_first(self, parts: list) -> None:
        seg = self.segs.pop(0)
        r = parts.pop(0) if parts else ""
        self._commit(seg.text)
        self.typed = self.typed[len(r):] if self.typed.startswith(r) else ""

    def freeze_all(self, keep_last: bool = False) -> None:
        """Всё напечатанное остаётся как есть и больше не исправляется.
        keep_last — последняя (текущая) фраза остаётся в журнале и будет напечатана заново
        (врач перешёл в другое окно)."""
        _, parts = self.desired()
        while len(self.segs) > (1 if keep_last else 0):
            self._freeze_first(parts)
        self.typed = ""
