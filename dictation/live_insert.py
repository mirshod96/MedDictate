"""Живой ввод: текст печатается в поле, пока врач ещё говорит.

Whisper распознаёт фразу целиком, поэтому «живость» строится так (LocalAgreement):
  * раз в ~1 с начатая фраза распознаётся заново → гипотеза H(n);
  * в поле печатаются целые слова, общие для H(n-1) и H(n) (два распознавания подряд согласны);
  * когда фраза закончилась, приходит окончательный текст F. Если напечатанное C
    расходится с F, лишние символы стираются Backspace и допечатывается правильный хвост.

Всё сравнивается на уровне уже отформатированного текста (пробелы, заглавные, «мм», «АД 130/85»),
поэтому окончательная правка обычно нулевая или в одно-два слова.
"""
from __future__ import annotations

import threading
from typing import Optional

from .formatter import Op


def common_prefix_len(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def _boundary(text: str, i: int) -> bool:
    return i >= len(text) or text[i] in " \n"


def stable_prefix(prev: str, cur: str) -> str:
    """Общее начало двух гипотез подряд по целым словам (LocalAgreement-2).
    Слово печатается, когда два распознавания подряд дали его одинаково —
    в том числе последнее, если фраза не изменилась (врач сделал короткую паузу)."""
    n = common_prefix_len(prev, cur)
    while n > 0 and not (_boundary(prev, n) and _boundary(cur, n)):
        n -= 1                                       # откат к границе слова, общей для обеих гипотез
    p = cur[:n]
    if n < len(cur) and cur[n] in " \n" and (n == len(prev) or prev[n] == cur[n]):
        p += cur[n]                                  # пробел после подтверждённого слова
    return p


def reconcile(committed: str, ops: list) -> list:
    """Операции, превращающие уже напечатанное `committed` в окончательный результат `ops`."""
    if not committed:
        return ops
    if ops and ops[0].kind == "text":
        final = ops[0].value
        k = common_prefix_len(committed, final)
        fix = [Op("key", "backspace")] * (len(committed) - k)
        rest = [Op("text", final[k:])] if final[k:] else []
        return fix + rest + ops[1:]
    return [Op("key", "backspace")] * len(committed) + ops


class LiveSession:
    """Состояние живого ввода одной фразы. Все методы — под общим замком."""

    def __init__(self):
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        self.committed = ""            # уже напечатано в поле
        self.prev_hypothesis: Optional[str] = None
        self.target = None             # окно, в которое печатаем
        self.closed = False            # фраза закончилась — ждём окончательный текст
        self.disabled = False          # окно сменилось — до конца фразы не печатаем

    def next_delta(self, rendered: str) -> str:
        """Новая гипотеза → текст, который можно допечатать прямо сейчас."""
        if self.closed or self.disabled:
            return ""
        prev, self.prev_hypothesis = self.prev_hypothesis, rendered
        if prev is None:
            return ""
        stable = stable_prefix(prev, rendered)
        if len(stable) <= len(self.committed) or not stable.startswith(self.committed):
            return ""                  # не продвинулись или гипотеза разошлась с напечатанным
        return stable[len(self.committed):]
