"""Числа словами → цифры для мгновенного движка (Vosk пишет «сто двадцать на восемьдесят»).

Whisper сам пишет цифры, а словарь и форматтер (АД 120/80, мм рт. ст.) рассчитаны на цифры,
поэтому текст Vosk сначала проходит через normalize_numbers().

  «сто двадцать на восемьдесят»            → «120 на 80»
  «тридцать шесть и шесть»                 → «36,6»      (температура 34–42)
  «тридцать шесть целых шесть десятых»     → «36,6»
  «две тысячи двадцать шесть»              → «2026»
  «одна таблетка»                          → без изменений (одиночное «один/одна» — слово)
  uz: «bir yuz yigirma» / «yuz yigirma»    → «120»
"""
from __future__ import annotations

import re

# слово → (значение, вид): unit 0–9, teen 10–19, ten 20–90, hundred 100–900, x100 «yuz», x1000 «тысяча/ming»
_RU = {
    "ноль": (0, "unit"), "нуль": (0, "unit"),
    "один": (1, "unit"), "одна": (1, "unit"), "одно": (1, "unit"),
    "два": (2, "unit"), "две": (2, "unit"), "три": (3, "unit"), "четыре": (4, "unit"), "пять": (5, "unit"),
    "шесть": (6, "unit"), "семь": (7, "unit"), "восемь": (8, "unit"), "девять": (9, "unit"),
    "десять": (10, "teen"), "одиннадцать": (11, "teen"), "двенадцать": (12, "teen"), "тринадцать": (13, "teen"),
    "четырнадцать": (14, "teen"), "пятнадцать": (15, "teen"), "шестнадцать": (16, "teen"),
    "семнадцать": (17, "teen"), "восемнадцать": (18, "teen"), "девятнадцать": (19, "teen"),
    "двадцать": (20, "ten"), "тридцать": (30, "ten"), "сорок": (40, "ten"), "пятьдесят": (50, "ten"),
    "шестьдесят": (60, "ten"), "семьдесят": (70, "ten"), "восемьдесят": (80, "ten"), "девяносто": (90, "ten"),
    "сто": (100, "hundred"), "двести": (200, "hundred"), "триста": (300, "hundred"), "четыреста": (400, "hundred"),
    "пятьсот": (500, "hundred"), "шестьсот": (600, "hundred"), "семьсот": (700, "hundred"),
    "восемьсот": (800, "hundred"), "девятьсот": (900, "hundred"),
    "тысяча": (1000, "x1000"), "тысячи": (1000, "x1000"), "тысяч": (1000, "x1000"),
}
_UZ = {
    "nol": (0, "unit"), "bir": (1, "unit"), "ikki": (2, "unit"), "uch": (3, "unit"), "to'rt": (4, "unit"),
    "besh": (5, "unit"), "olti": (6, "unit"), "yetti": (7, "unit"), "sakkiz": (8, "unit"), "to'qqiz": (9, "unit"),
    "o'n": (10, "ten"), "yigirma": (20, "ten"), "o'ttiz": (30, "ten"), "qirq": (40, "ten"), "ellik": (50, "ten"),
    "oltmish": (60, "ten"), "yetmish": (70, "ten"), "sakson": (80, "ten"), "to'qson": (90, "ten"),
    "yuz": (100, "x100"), "ming": (1000, "x1000"),
}
_WORDS = {**_RU, **_UZ}
_LONE_WORDS = {"один", "одна", "одно", "bir"}          # одно такое слово не превращаем в «1»
_TENTHS = {"десятых": 1, "десятая": 1, "сотых": 2, "сотая": 2}

_ALLOWED_AFTER = {
    "unit": {None, "ten", "hundred", "x100", "x1000"},
    "teen": {None, "hundred", "x100", "x1000"},
    "ten": {None, "hundred", "x100", "x1000"},
    "hundred": {None, "x1000"},
}


def _norm(tok: str) -> str:
    return tok.lower().replace("ё", "е").replace("ʻ", "'").replace("’", "'").replace("‘", "'")


def _parse(tokens: list, i: int):
    """Самое длинное число, начинающееся с tokens[i]: (значение, следующий индекс) или None."""
    total, group, last, j, used = 0, 0, None, i, 0
    while j < len(tokens):
        w = _WORDS.get(_norm(tokens[j]))
        if w is None:
            break
        val, kind = w
        if kind in _ALLOWED_AFTER:
            if last not in _ALLOWED_AFTER[kind] or (kind == "unit" and val == 0 and last is not None):
                break
            group += val
        elif kind == "x100":
            if last not in (None, "unit") or group >= 10:
                break
            group = (group or 1) * 100
        else:                                   # x1000
            if total or last == "x1000":
                break
            total, group = (group or 1) * 1000, 0
        last, j, used = kind, j + 1, used + 1
        if val == 0:
            break                               # «ноль» — только отдельным числом
    if used == 0:
        return None
    if used == 1 and _norm(tokens[i]) in _LONE_WORDS:
        return None
    return total + group, j


_GEN = {"двух": 2, "трех": 3, "четырех": 4, "пяти": 5, "шести": 6, "семи": 7, "восьми": 8, "девяти": 9,
        "десяти": 10, "одной": 1}

# Дроби собираются уже по цифрам — так одинаково работают и слова Vosk («пять целых две»),
# и цифры («5 целых 2»), и смешанные формы.
_ONE = r"(?:\d+|одна|один|одно|одной)"
_FRAC_UNIT = r"(?:\s+(десят\w*|сот\w*|тысячн\w*))?"
_RE_DECIMAL = re.compile(
    rf"(?<![\d,])(\d+)\s+(?:целых|целая|целого|целые|запятая)(?:\s+и)?\s+({_ONE}){_FRAC_UNIT}(?![\d\w])", re.I)
_RE_AND_TENTHS = re.compile(rf"(?<![\d,])(\d+)\s+и\s+({_ONE})\s+(десят\w*|сот\w*|тысячн\w*)(?![\w])", re.I)
_RE_TEMP = re.compile(r"(?<![\d,])(3[4-9]|4[0-2])\s+и\s+(\d)(?![\d,]|\s+\d)")


def _frac(digits: str, unit: str) -> str:
    digits = {"одна": "1", "один": "1", "одно": "1", "одной": "1"}.get(digits.lower(), digits)
    places = 3 if unit and unit.lower().startswith("тысячн") else 2 if unit and unit.lower().startswith("сот") else 0
    return digits.zfill(places) if places else digits


def _join_decimals(text: str) -> str:
    text = _RE_DECIMAL.sub(lambda m: f"{m.group(1)},{_frac(m.group(2), m.group(3))}", text)
    text = _RE_AND_TENTHS.sub(lambda m: f"{m.group(1)},{_frac(m.group(2), m.group(3))}", text)
    return _RE_TEMP.sub(r"\1,\2", text)


def normalize_numbers(text: str) -> str:
    if not text:
        return text
    tokens = text.split()
    out, i = [], 0
    while i < len(tokens):
        parsed = _parse(tokens, i)
        if parsed is None:
            g = _GEN.get(_norm(tokens[i]))
            # «пять целых двух десятых»: родительный падеж — только в дробной части
            if g is not None and out and _norm(out[-1]) in ("целых", "целая", "запятая", "и"):
                out.append(str(g))
            else:
                out.append(tokens[i])
            i += 1
            continue
        value, i = parsed
        out.append(str(value))
    result = _join_decimals(" ".join(out))
    return re.sub(r"(?<=\d) (?=%)", "", result)
