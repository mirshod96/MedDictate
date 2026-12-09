"""Офлайн-постобработка распознанного текста по правилам словаря.

Порядок применения:
1. replacements        — исправление частых ошибок распознавания (целые слова/фразы);
2. units               — «12 миллиметров» → «12 мм» (только после числа);
3. regex_replacements  — составные правила: «130 на 85» → «130/85», «12 на 15 мм» → «12×15 мм»;
4. case_fixes          — регистр аббревиатур и фамилий: «экг» → «ЭКГ».
"""
from __future__ import annotations

import logging
import re

from .vocabulary import Vocabulary

log = logging.getLogger(__name__)
_FLAGS = re.IGNORECASE | re.UNICODE


def _phrase_regex(phrase: str) -> re.Pattern:
    body = r"\s+".join(re.escape(w) for w in phrase.split())
    return re.compile(rf"(?<!\w){body}(?!\w)", _FLAGS)


def _literal(repl: str):
    # функция-замена: не интерпретирует обратные слэши в строке замены
    return lambda _m: repl


class PostProcessor:
    def __init__(self, vocab: Vocabulary):
        by_len = lambda kv: -len(kv[0])  # длинные фразы раньше коротких
        self._replacements = [(_phrase_regex(k), _literal(v))
                              for k, v in sorted(vocab.replacements.items(), key=by_len)]
        self._units = []
        for u in vocab.units:
            sep = " " if u.get("space", True) else ""
            try:
                pat = re.compile(rf"(?<=\d)\s*(?:{u['pattern']})(?!\w)", _FLAGS)
            except re.error as exc:
                log.error("Ошибка в правиле единиц %r: %s", u["pattern"], exc)
                continue
            self._units.append((pat, _literal(sep + u["unit"])))
        self._regex = []
        for r in vocab.regex_replacements:
            try:
                self._regex.append((re.compile(r["pattern"], _FLAGS), r.get("replace", "")))
            except re.error as exc:
                log.error("Ошибка в regex-правиле %r: %s", r["pattern"], exc)
        self._case = [(_phrase_regex(k), _literal(v))
                      for k, v in sorted(vocab.case_fixes.items(), key=by_len)]

    def process(self, text: str) -> str:
        if not text:
            return text
        for pat, rep in self._replacements:
            text = pat.sub(rep, text)
        for pat, rep in self._units:
            text = pat.sub(rep, text)
        for pat, rep in self._regex:
            text = pat.sub(rep, text)
        for pat, rep in self._case:
            text = pat.sub(rep, text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"[ \t]+([,.;:!?%)»])", r"\1", text)
        return text.strip()
