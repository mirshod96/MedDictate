"""Мгновенный движок распознавания (Vosk / Kaldi) — слова появляются, пока врач говорит.

В отличие от Whisper, который распознаёт фразу целиком после паузы, Vosk работает потоком:
каждые ~0.1 с выдаёт текущую гипотезу. Малая модель (~45 МБ) успевает за речью на любом
компьютере, даже на старом двухъядерном, и работает полностью локально.

Модели (по языку из config.json → language) скачиваются один раз с alphacephei.com
(официальный сайт Vosk) в папку models/vosk.
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

BASE_URL = "https://alphacephei.com/vosk/models/"


@dataclass(frozen=True)
class VoskModelInfo:
    name: str
    size_mb: int

    @property
    def url(self) -> str:
        return f"{BASE_URL}{self.name}.zip"


VOSK_MODELS = {
    "ru": VoskModelInfo("vosk-model-small-ru-0.22", 45),
    "uz": VoskModelInfo("vosk-model-small-uz-0.22", 49),
    "en": VoskModelInfo("vosk-model-small-en-us-0.15", 40),
    "kk": VoskModelInfo("vosk-model-small-kz-0.42", 58),
}


# Большие модели: ошибок примерно в 2–2.5 раза меньше, но 1.8 ГБ на диске и до ~16 ГБ памяти
VOSK_LARGE = {"ru": VoskModelInfo("vosk-model-ru-0.42", 1800)}


def lang_of(cfg) -> str:
    return (cfg.language or "ru").split("-")[0].lower()


def has_large(cfg) -> bool:
    return lang_of(cfg) in VOSK_LARGE


def vosk_info(cfg, large: bool = None) -> VoskModelInfo:
    large = cfg.stt.vosk_large if large is None else large
    if large and has_large(cfg):
        return VOSK_LARGE[lang_of(cfg)]
    return VOSK_MODELS.get(lang_of(cfg), VOSK_MODELS["ru"])


def vosk_dir(cfg) -> Path:
    if cfg.stt.vosk_model:
        return cfg.resolve(Path(cfg.stt.vosk_model).expanduser())
    return cfg.resolve(cfg.stt.model_dir) / "vosk" / vosk_info(cfg).name


def is_vosk_dir(path: Path) -> bool:
    return path.is_dir() and (path / "am").is_dir() and (path / "conf").is_dir()


def is_vosk_installed(cfg) -> bool:
    return is_vosk_dir(vosk_dir(cfg))


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for member in zf.infolist():
        target = (dest / member.filename).resolve()
        if root != target and root not in target.parents:
            raise RuntimeError(f"подозрительный путь в архиве: {member.filename}")
    zf.extractall(dest)


def download_vosk(cfg, on_progress: Optional[Callable[[int, int], None]] = None,
                  on_done: Optional[Callable[[Optional[str]], None]] = None) -> threading.Thread:
    """Скачивает и распаковывает модель в фоне. on_progress(байт, всего), on_done(None | ошибка)."""
    info = vosk_info(cfg)
    dest = cfg.resolve(cfg.stt.model_dir) / "vosk"

    def run() -> None:
        import urllib.request
        from .mobile.tunnel import ssl_context
        tmp_zip = dest / f"{info.name}.zip.part"
        tmp_dir = dest / f".{info.name}.tmp"
        try:
            dest.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(info.url, headers={"User-Agent": "MedDictate"})
            with urllib.request.urlopen(req, timeout=30, context=ssl_context()) as resp, open(tmp_zip, "wb") as f:
                total = int(resp.headers.get("Content-Length") or info.size_mb * 1024 * 1024)
                done = 0
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(done, total)
            shutil.rmtree(tmp_dir, ignore_errors=True)
            with zipfile.ZipFile(tmp_zip) as zf:
                _safe_extract(zf, tmp_dir)
            inner = next((p for p in [tmp_dir / info.name, *tmp_dir.iterdir()] if is_vosk_dir(p)), None)
            if inner is None:
                raise RuntimeError("в архиве нет модели Vosk")
            final = dest / info.name
            shutil.rmtree(final, ignore_errors=True)
            inner.replace(final)
            log.info("Модель Vosk установлена: %s", final)
            if on_done:
                on_done(None)
        except Exception as exc:  # noqa: BLE001
            log.exception("Не удалось скачать модель Vosk")
            if on_done:
                on_done(str(exc))
        finally:
            tmp_zip.unlink(missing_ok=True)
            shutil.rmtree(tmp_dir, ignore_errors=True)

    t = threading.Thread(target=run, name="vosk-download", daemon=True)
    t.start()
    return t


class VoskStream:
    """Потоковое распознавание. Методы вызываются из одного потока (поток обработки звука)."""

    PARTIAL_EVERY = 3                     # кадров по 30 мс между запросами гипотезы

    def __init__(self, model_path: Path, sample_rate: int = 16000):
        self.model_path = Path(model_path)
        self.sr = sample_rate
        self._model = None
        self._rec = None
        self._done: list = []              # окончательные куски текущей фразы (Vosk сам режет по паузам)
        self._partial = ""
        self._frames = 0

    def load(self) -> None:
        import vosk
        vosk.SetLogLevel(-1)
        self._model = vosk.Model(model_path=str(self.model_path))
        self._new_recognizer()

    def _new_recognizer(self) -> None:
        import vosk
        self._rec = vosk.KaldiRecognizer(self._model, self.sr)
        try:
            self._rec.SetWords(False)
        except AttributeError:
            pass

    @property
    def loaded(self) -> bool:
        return self._rec is not None

    @staticmethod
    def _text(js: str, key: str) -> str:
        try:
            return (json.loads(js).get(key) or "").strip()
        except ValueError:
            return ""

    def reset(self) -> None:
        if self._rec is not None:
            self._rec.Reset()
        self._done, self._partial, self._frames = [], "", 0

    def accept(self, pcm_bytes: bytes) -> Optional[str]:
        """Кусок звука → текущий текст фразы, если он изменился (иначе None)."""
        if self._rec is None:
            return None
        before = self.current()
        if self._rec.AcceptWaveform(pcm_bytes):
            t = self._text(self._rec.Result(), "text")
            if t:
                self._done.append(t)
            self._partial = ""
        else:
            self._frames += 1
            if self._frames % self.PARTIAL_EVERY:
                return None
            self._partial = self._text(self._rec.PartialResult(), "partial")
        now = self.current()
        return now if now != before else None

    def current(self) -> str:
        return " ".join(x for x in (*self._done, self._partial) if x)

    def finish(self) -> str:
        """Конец фразы: окончательный текст, распознаватель готов к следующей."""
        if self._rec is None:
            return ""
        t = self._text(self._rec.FinalResult(), "text")
        parts = [*self._done, t] if t else list(self._done)
        self._done, self._partial, self._frames = [], "", 0
        self._rec.Reset()
        return " ".join(p for p in parts if p)
