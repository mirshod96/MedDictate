"""Опциональный корректор на локальной LLM (Ollama и совместимые API).

Безопасность: разрешены только адреса localhost; системные прокси игнорируются,
чтобы текст с персональными данными гарантированно не ушёл в сеть.
Ответ модели отбрасывается, если он заметно отличается по длине или добавляет строки —
LLM не должна дописывать клинические факты.
"""
from __future__ import annotations

import json
import logging
import urllib.request
from urllib.parse import urlparse

from .config import LLMConfig

log = logging.getLogger(__name__)
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

_PROMPT = (
    "Ты корректор медицинской диктовки. Исправь только ошибки распознавания речи: "
    "неверно услышанные медицинские термины, названия препаратов, латынь. "
    "Не добавляй и не удаляй сведения, не меняй числа, не перефразируй. "
    "Верни только исправленный текст без пояснений.\n"
    "Справочные термины: {terms}\n"
    "Текст: {text}"
)


class LocalLLMCorrector:
    def __init__(self, cfg: LLMConfig, terms: list):
        host = urlparse(cfg.endpoint).hostname
        if host not in _LOCAL_HOSTS:
            raise ValueError(f"LLM-корректор разрешён только на localhost, указан: {host}")
        self.cfg = cfg
        self.terms = ", ".join(terms[:80])
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def correct(self, text: str) -> str:
        if len(text) < 12:
            return text
        body = json.dumps({
            "model": self.cfg.model,
            "prompt": _PROMPT.format(terms=self.terms, text=text),
            "stream": False,
            "options": {"temperature": 0},
        }).encode("utf-8")
        req = urllib.request.Request(self.cfg.endpoint, data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=self.cfg.timeout_s) as resp:
                out = json.loads(resp.read().decode("utf-8")).get("response", "")
        except Exception as exc:
            log.warning("LLM-корректор недоступен (%s) — текст оставлен без изменений", type(exc).__name__)
            return text
        out = out.strip().strip('"«»').strip()
        if not out or "\n" in out:
            return text
        if abs(len(out) - len(text)) / max(len(text), 1) > self.cfg.max_length_change:
            log.info("LLM-корректор: ответ отклонён (слишком сильное изменение)")
            return text
        return out
