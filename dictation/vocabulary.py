"""Медицинские словари: загрузка, слияние и построение initial_prompt для Whisper."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)


def _no_comments(d: dict) -> dict:
    return {k: v for k, v in (d or {}).items() if not str(k).startswith("_")}


@dataclass
class Vocabulary:
    prompt_terms: list = field(default_factory=list)        # термины-подсказки для Whisper
    replacements: dict = field(default_factory=dict)        # частые ошибки → правильное написание
    regex_replacements: list = field(default_factory=list)  # [{"pattern": ..., "replace": ...}]
    units: list = field(default_factory=list)               # [{"pattern": ..., "unit": ..., "space": bool}]
    case_fixes: dict = field(default_factory=dict)          # «экг» → «ЭКГ», «ортнера» → «Ортнера»

    def merge(self, other: "Vocabulary") -> None:
        seen = {t.lower() for t in self.prompt_terms}
        for t in other.prompt_terms:
            if t.lower() not in seen:
                self.prompt_terms.append(t)
                seen.add(t.lower())
        self.replacements.update(other.replacements)
        self.regex_replacements.extend(other.regex_replacements)
        self.units.extend(other.units)
        self.case_fixes.update(other.case_fixes)


def load_vocabulary_file(path: Path) -> Vocabulary:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Vocabulary(
        prompt_terms=[str(t) for t in data.get("prompt_terms", [])],
        replacements=_no_comments(data.get("replacements", {})),
        regex_replacements=[r for r in data.get("regex_replacements", []) if "pattern" in r],
        units=[u for u in data.get("units", []) if "pattern" in u and "unit" in u],
        case_fixes=_no_comments(data.get("case_fixes", {})),
    )


def load_vocabularies(paths: Iterable[Path]) -> Vocabulary:
    vocab = Vocabulary()
    for p in paths:
        p = Path(p)
        if not p.exists():
            log.warning("Словарь не найден: %s", p)
            continue
        try:
            vocab.merge(load_vocabulary_file(p))
        except (json.JSONDecodeError, OSError) as exc:
            log.error("Не удалось загрузить словарь %s: %s", p, exc)
    return vocab


def _compose(header: str, terms: list) -> str:
    body = ", ".join(terms)
    header = header.strip()
    if not body:
        return header
    return f"{header} {body}." if header else f"{body}."


def build_initial_prompt(
    header: str,
    terms: list,
    max_tokens: int,
    count_tokens: Optional[Callable[[str], int]] = None,
) -> str:
    """Собирает подсказку для Whisper, не превышая лимит токенов.

    Термины идут в порядке приоритета: важные ставьте в начало списка.
    Если токенизатор модели недоступен, используется грубая оценка по символам.
    """
    count = count_tokens or (lambda s: int(len(s) / 2.2) + 1)
    chosen: list = []
    for term in terms:
        if count(_compose(header, chosen + [term])) > max_tokens:
            break
        chosen.append(term)
    if len(chosen) < len(terms):
        log.info("initial_prompt: вошло %d из %d терминов (лимит %d токенов)",
                 len(chosen), len(terms), max_tokens)
    return _compose(header, chosen)


# ---------------------------------------------------------------------------------------------
# «Мои исправления»: частые ошибки распознавания конкретного врача → правильное написание.
# Отдельный файл в папке пользователя, подключается ко всем профилям последним (перекрывает словарь).
# ---------------------------------------------------------------------------------------------
def corrections_path(cfg) -> Path:
    return cfg.resolve("data/corrections.json")


def load_corrections(cfg) -> dict:
    p = corrections_path(cfg)
    if not p.exists():
        return {}
    try:
        return _no_comments(json.loads(p.read_text(encoding="utf-8")).get("replacements", {}))
    except (json.JSONDecodeError, OSError) as exc:
        log.error("Не удалось прочитать %s: %s", p, exc)
        return {}


def save_corrections(cfg, pairs: dict) -> Path:
    p = corrections_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    clean = {" ".join(k.split()).lower(): v.strip() for k, v in pairs.items() if k.strip() and v.strip()}
    data = {"_описание": "Мои исправления: как распознаётся → как должно быть. Редактируется в меню "
                         "«Мои исправления…». Действует во всех профилях.",
            "replacements": clean}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return p
