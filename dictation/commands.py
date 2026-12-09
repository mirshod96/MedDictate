"""Движок голосовых команд и макросов.

Распознанная фраза превращается в последовательность действий (Action):
TEXT (обычный текст), PUNCT (знак), NEWLINE, KEY (сочетание клавиш),
MACRO (готовый шаблон), CONTROL (управление самим приложением).

Сопоставление идёт по самой длинной фразе: «точка с запятой» побеждает «точку».
Новые встроенные команды добавляются в BUILTIN_COMMANDS одной строкой.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger(__name__)


class ActionType(Enum):
    TEXT = "text"
    PUNCT = "punct"
    NEWLINE = "newline"
    KEY = "key"
    MACRO = "macro"
    CONTROL = "control"


@dataclass(frozen=True)
class Action:
    type: ActionType
    value: str = ""
    space_before: bool = False     # для PUNCT: нужен ли пробел перед знаком
    space_after: bool = True       # для PUNCT: нужен ли пробел после знака
    capitalize_next: bool = False  # после знака — с заглавной
    new_line: bool = False         # для MACRO: начинать с новой строки


@dataclass
class Macro:
    phrases: list
    text: str
    new_line: bool = False
    title: str = ""          # подпись кнопки на телефоне

    def display_title(self) -> str:
        t = self.title or (self.phrases[0] if self.phrases else "Макрос")
        return t[:1].upper() + t[1:]


def _p(char: str, *, space_before: bool = False, space_after: bool = True, cap: bool = False) -> Action:
    return Action(ActionType.PUNCT, char, space_before, space_after, cap)


# Клавиши задаются логическими именами; конкретное сочетание выбирает платформа:
# delete_word → Ctrl+Backspace (Windows) / Option+Backspace (macOS), undo → Ctrl+Z / Cmd+Z.
PERIOD = _p(".", cap=True)
COMMA = _p(",")
COLON = _p(":")
SEMICOLON = _p(";")
DASH = _p("—", space_before=True)
QUESTION = _p("?", cap=True)
NEWLINE = Action(ActionType.NEWLINE, "\n")
PARAGRAPH = Action(ActionType.NEWLINE, "\n\n")
DELETE_WORD = Action(ActionType.KEY, "delete_word")
UNDO = Action(ActionType.KEY, "undo")

BUILTIN_COMMANDS: list = [
    (("точка",), PERIOD),
    (("запятая",), COMMA),
    (("двоеточие",), COLON),
    (("точка с запятой",), SEMICOLON),
    (("тире",), DASH),
    (("дефис",), _p("-", space_after=False)),
    (("вопросительный знак",), QUESTION),
    (("восклицательный знак",), _p("!", cap=True)),
    (("открыть скобку", "открыть скобки", "скобка открывается"), _p("(", space_before=True, space_after=False)),
    (("закрыть скобку", "закрыть скобки", "скобка закрывается"), _p(")")),
    (("открыть кавычки",), _p("«", space_before=True, space_after=False)),
    (("закрыть кавычки",), _p("»")),
    (("слэш", "слеш", "косая черта"), _p("/", space_after=False)),
    (("новая строка", "с новой строки"), NEWLINE),
    (("новый абзац", "с нового абзаца"), PARAGRAPH),
    (("удалить слово", "удали слово", "удалить последнее слово"), DELETE_WORD),
    (("отменить ввод", "отмена ввода"), UNDO),
    (("стоп запись", "остановить запись"), Action(ActionType.CONTROL, "stop")),
]

# Быстрые кнопки пульта на смартфоне: id → (подпись, действие)
QUICK_COMMANDS: dict = {
    "period": ("Точка", PERIOD),
    "comma": ("Запятая", COMMA),
    "colon": ("Двоеточие", COLON),
    "question": ("?", QUESTION),
    "dash": ("Тире", DASH),
    "newline": ("Новая строка", NEWLINE),
    "paragraph": ("Новый абзац", PARAGRAPH),
    "delete_word": ("Удалить слово", DELETE_WORD),
    "undo": ("Отменить", UNDO),
}

_EDGE_PUNCT = ".,!?;:…«»\"'()[]—–-"
_SENTENCE_START = re.compile(r"(^|[.!?…]\s+)([A-ZА-ЯЁ])(?=[a-zа-яё]|\s|$)")   # «А также» → «а также»
_AUTO_PUNCT = re.compile(r"(?<!\d)[.,]|[.,](?!\d)|[!?;:…]")   # «12,5» и «3.5» сохраняются
_LONE_DASH = re.compile(r"(?:^|\s)[—–-](?=\s|$)")


# Слова-паразиты и звуки-паузы, которые Whisper записывает дословно.
# Осторожно с настоящими словами: союз «а», «мм» (миллиметры), «ум», «ну» — НЕ удаляются.
FILLER_PATTERN = (
    r"у+г+у+|а+г+а+|а{2,}|э+|э+м+|м{3,}|х+м+|у+м{2,}|ы{2,}|о{2,}|"
    r"(?:[аэмыу]+-)+[аэмыу]+|uh+|um+|hm+|m{3,}"
)
_FILLER_RE = re.compile(rf"(?:{FILLER_PATTERN})", re.IGNORECASE)


def is_filler(norm_token: str, extra: frozenset = frozenset()) -> bool:
    return bool(norm_token) and (norm_token in extra or _FILLER_RE.fullmatch(norm_token) is not None)


def remove_fillers(text: str, extra=()) -> str:
    """Для предпросмотра: убирает слова-паразиты, сохраняя остальной текст как есть."""
    extra = frozenset(normalize_token(w) for w in extra)
    kept = [t for t in text.split() if not is_filler(normalize_token(t), extra)]
    return " ".join(kept)


def normalize_token(token: str) -> str:
    return token.lower().replace("ё", "е").strip(_EDGE_PUNCT)


def normalize_phrase(phrase: str) -> tuple:
    return tuple(t for t in (normalize_token(x) for x in phrase.split()) if t)


def strip_auto_punctuation(text: str) -> str:
    """Убирает пунктуацию, которую Whisper расставил сам, и заглавные в начале его «предложений»."""
    text = _SENTENCE_START.sub(lambda m: m.group(1) + m.group(2).lower(), text)
    text = _AUTO_PUNCT.sub(" ", text)
    text = _LONE_DASH.sub(" ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def load_macros(paths: Iterable[Path]) -> list:
    """Читает macros.json. Поддерживаются русские и английские ключи;
    "текст" может быть строкой или списком строк (склеиваются через \\n)."""
    result: list = []
    for p in paths:
        p = Path(p)
        if not p.exists():
            log.warning("Файл макросов не найден: %s", p)
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log.error("Не удалось загрузить макросы %s: %s", p, exc)
            continue
        items = data if isinstance(data, list) else (data.get("макросы") or data.get("macros") or [])
        for item in items:
            phrases = item.get("команды") or item.get("commands") or []
            text = item.get("текст", item.get("text"))
            if isinstance(text, list):
                text = "\n".join(str(x) for x in text)
            if not phrases or text is None:
                log.warning("Макрос без команд или текста пропущен: %s", item)
                continue
            new_line = bool(item.get("на_новой_строке", item.get("new_line", False)))
            title = str(item.get("название", item.get("title", "")))
            result.append(Macro(list(phrases), str(text), new_line, title))
    return result


class CommandParser:
    def __init__(
        self,
        macros: Iterable[Macro] = (),
        *,
        strip_punctuation: bool = True,
        literal_prefix: str = "буквально",
        macro_prefixes: Iterable[str] = ("вставить", "вставь"),
        fuzzy_threshold: float = 0.86,
        remove_fillers: bool = True,
        extra_fillers: Iterable[str] = (),
    ):
        self._strip = strip_punctuation
        self._fillers = remove_fillers
        self._extra_fillers = frozenset(normalize_token(w) for w in extra_fillers if w)
        self._literal = normalize_token(literal_prefix) if literal_prefix else ""
        self._prefixes = {normalize_token(p) for p in macro_prefixes if p}
        self._fuzzy = fuzzy_threshold
        self._index: dict = {}
        self._macro_phrases: dict = {}

        for phrases, action in BUILTIN_COMMANDS:
            for phrase in phrases:
                self._index[normalize_phrase(phrase)] = action

        for macro in macros:
            action = Action(ActionType.MACRO, macro.text, new_line=macro.new_line)
            for phrase in macro.phrases:
                key = normalize_phrase(phrase)
                if not key:
                    continue
                if key in self._index and self._index[key].type is not ActionType.MACRO:
                    log.warning("Макрос %r перекрывает встроенную команду", phrase)
                self._index[key] = action
                self._macro_phrases[key] = action
                for prefix in self._prefixes:
                    self._index[(prefix,) + key] = action

        self._max_len = max((len(k) for k in self._index), default=1)
        self._max_macro_len = max((len(k) for k in self._macro_phrases), default=0)

    def _whole_utterance_macro(self, text: str) -> Optional[Action]:
        """Если вся фраза — это команда макроса (возможно, распознанная с ошибкой), вернуть макрос."""
        norm = normalize_phrase(text)
        if not norm or not self._macro_phrases:
            return None
        if norm[0] in self._prefixes and len(norm) > 1:
            norm = norm[1:]
        if norm in self._macro_phrases:
            return self._macro_phrases[norm]
        # нечёткое сравнение только для коротких фраз из 2+ слов — защита от ложных срабатываний
        if len(norm) < 2 or len(norm) > self._max_macro_len + 1:
            return None
        joined = " ".join(norm)
        best, best_score = None, 0.0
        for key, action in self._macro_phrases.items():
            if len(key) < 2:
                continue
            score = difflib.SequenceMatcher(None, joined, " ".join(key)).ratio()
            if score > best_score:
                best, best_score = action, score
        return best if best_score >= self._fuzzy else None

    def parse(self, text: str) -> list:
        text = (text or "").strip()
        if not text:
            return []
        macro = self._whole_utterance_macro(text)
        if macro is not None:
            return [macro]
        if self._strip:
            text = strip_auto_punctuation(text)

        tokens = text.split()
        norms = [normalize_token(t) for t in tokens]
        actions: list = []
        buf: list = []

        def flush() -> None:
            if buf:
                actions.append(Action(ActionType.TEXT, " ".join(buf)))
                buf.clear()

        i, n = 0, len(tokens)
        while i < n:
            if not norms[i]:                       # токен из одной пунктуации
                if not self._strip:
                    buf.append(tokens[i])
                i += 1
                continue
            if self._literal and norms[i] == self._literal and i + 1 < n:
                buf.append(tokens[i + 1])          # «буквально точка» → слово «точка»
                i += 2
                continue
            if self._fillers and is_filler(norms[i], self._extra_fillers):
                i += 1                             # «угу», «эээ», «ммм» — не вставляем
                continue
            for length in range(min(self._max_len, n - i), 0, -1):
                action = self._index.get(tuple(norms[i:i + length]))
                if action is not None:
                    flush()
                    actions.append(action)
                    i += length
                    break
            else:
                buf.append(tokens[i])
                i += 1
        flush()
        return actions
