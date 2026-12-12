"""Мгновенный ввод (Vosk-черновик + исправление Whisper) на имитации поля ввода."""
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dictation.config import AppConfig  # noqa: E402
from dictation.controller import DictationController  # noqa: E402
from dictation.draft import DraftLedger  # noqa: E402
from dictation.numbers import normalize_numbers  # noqa: E402
from dictation.platforms.base import PlatformAPI  # noqa: E402
from dictation.stt_vosk import _safe_extract  # noqa: E402

SR = 16000


class Field(PlatformAPI):
    """Текстовое поле: набор, Backspace, вставка. self.text — что видит врач."""
    name = "field"

    def __init__(self):
        self.text, self.keys, self.self_focused, self.window = "", [], False, 1
        self.typed_at = []

    def get_focus_target(self):
        return self.window

    def is_self_focused(self):
        return self.self_focused

    def paste_text(self, text, cfg):
        self.text += text

    def type_text(self, text, cfg):
        self.text += text
        self.typed_at.append(time.monotonic())

    def send_key(self, name):
        if name == "backspace":
            self.text = self.text[:-1]
        elif name == "delete_word":
            self.text = self.text.rstrip(" ")
            self.text = self.text[:self.text.rfind(" ") + 1] if " " in self.text else ""
        else:
            self.keys.append(name)

    def create_hotkeys(self, cfg, **cb):
        class _D:
            def start(self): ...
            def stop(self): ...
        return _D()


class FakeVosk:
    """Каждые `every` кадров выдаёт следующее слово фразы; finish() — вся фраза."""
    loaded = True

    def __init__(self, phrase, every=10):
        self.words, self.every, self.n = phrase.split(), every, 0

    def load(self): ...

    def reset(self):
        self.n = 0

    def accept(self, _b):
        self.n += 1
        if self.n % self.every == 0 and self.n // self.every <= len(self.words):
            return " ".join(self.words[:self.n // self.every])
        return None

    def finish(self):
        k = min(len(self.words), self.n // self.every)
        self.n = 0
        return " ".join(self.words) if k else ""


class FakeWhisper:
    loaded = True

    def __init__(self, text=""):
        self.text, self.calls = text, 0

    def load(self): ...
    def close(self): ...

    def count_tokens(self, t):
        return len(t) // 3

    def transcribe(self, audio, prompt=None, hotwords=None, fast=False):
        self.calls += 1
        return self.text


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def make(mode="instant", phrase="", whisper=""):
    cfg = AppConfig.load(ROOT / "config.json")
    cfg.stt.mode = mode
    cfg.audio.source = "mobile"
    cfg.audio.vad_backend = "energy"
    cfg.audio.ptt_tail_ms = 0
    cfg.mobile.enabled = False
    field = Field()
    ctrl = DictationController(cfg, field)
    ctrl.vosk = FakeVosk(phrase)
    ctrl.recognizer = FakeWhisper(whisper)
    ctrl.start()
    assert wait_for(lambda: ctrl.snapshot()["status"] == "ready"), ctrl.snapshot()
    if mode == "hybrid":
        assert wait_for(lambda: ctrl._whisper_ready)
    return ctrl, field


def settle(ctrl):
    wait_for(lambda: ctrl._draft_q.empty() and ctrl._queue.empty(), 3)
    time.sleep(0.15)


class TestNumbers(unittest.TestCase):
    def test_cases(self):
        for src, want in [("ад сто тридцать на восемьдесят пять", "ад 130 на 85"),
                          ("температура тридцать шесть и шесть", "температура 36,6"),
                          ("ноль целых пять десятых", "0,5"), ("одна таблетка", "одна таблетка"),
                          ("двадцать одна таблетка", "21 таблетка"), ("две тысячи двадцать шесть", "2026"),
                          ("yuz yigirma besh", "125"), ("пульс семьдесят два", "пульс 72"),
                          # дроби — и словами (Vosk), и цифрами (Whisper)
                          ("пять целых две", "5,2"), ("5 целых 2", "5,2"), ("5 целых две", "5,2"),
                          ("пять целых и две", "5,2"), ("пять целых двух десятых", "5,2"),
                          ("ноль целых пять сотых", "0,05"), ("тридцать семь и две десятых", "37,2"),
                          ("36 и 6", "36,6"), ("пять запятая два", "5,2"), ("пять и две", "5 и 2"),
                          ("две целых пять десятых процента", "2,5 процента"),
                          ("пять целых двадцать пять сотых", "5,25")]:
            self.assertEqual(normalize_numbers(src), want)


class TestCorrections(unittest.TestCase):
    def test_saved_corrections_apply_without_restart(self):
        import os
        from dictation import paths
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get("MEDDICTATE_HOME")
            os.environ["MEDDICTATE_HOME"] = d
            try:
                cfg_path = paths.ensure_user_files()
                cfg = AppConfig.load(cfg_path)
                cfg.stt.mode = "instant"
                cfg.audio.source = "mobile"
                cfg.mobile.enabled = False
                f = Field()
                ctrl = DictationController(cfg, f)
                ctrl.vosk = FakeVosk("")
                ctrl.recognizer = FakeWhisper()
                ctrl.start()
                self.assertTrue(wait_for(lambda: ctrl.snapshot()["status"] == "ready"))
                from dictation.vocabulary import load_corrections, save_corrections
                save_corrections(cfg, {"Гипер тензия": "гипертензия", "": "x"})
                self.assertEqual(load_corrections(cfg), {"гипер тензия": "гипертензия"})
                ctrl.load_profile(ctrl.snapshot()["profile"])
                ctrl._draft_q.put(("final", 1, "артериальная гипер тензия"))
                self.assertTrue(wait_for(lambda: f.text == "Артериальная гипертензия"), f.text)
                ctrl.shutdown()
            finally:
                if old is None:
                    os.environ.pop("MEDDICTATE_HOME", None)
                else:
                    os.environ["MEDDICTATE_HOME"] = old


class TestLedger(unittest.TestCase):
    def _ledger(self):
        self.screen = ""

        def typ(ops):
            for o in ops:
                self.screen = self.screen[:-1] if o.kind == "key" else self.screen + o.value
        def render(fmt, t):
            out = (" " if fmt["n"] else "") + t
            fmt["n"] += 1
            return out
        return DraftLedger(render, lambda: {"n": 0}, lambda t: None, typ)

    def test_partial_final_fix(self):
        led = self._ledger()
        led.partial("печень")
        led.sync()
        led.partial("печень не увеличен")
        led.sync()
        self.assertEqual(self.screen, "печень не увеличен")
        led.finalize(1, "печень не увеличен")
        led.sync()
        led.partial("селезёнка")
        led.sync()
        led.fix(1, "печень не увеличена")
        led.sync(limit_backspaces=True)
        self.assertEqual(self.screen, "печень не увеличена селезёнка")

    def test_old_phrases_freeze(self):
        led = self._ledger()
        for i in range(1, 6):
            led.finalize(i, f"фраза{i}")
            led.sync()
        self.assertFalse(led.has(1))
        self.assertTrue(led.has(5))
        self.assertFalse(led.fix(1, "x"))

    def test_safe_extract_rejects_traversal(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / "a.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("../evil.txt", "x")
            with zipfile.ZipFile(z) as zf, self.assertRaises(RuntimeError):
                _safe_extract(zf, Path(d) / "out")


class TestInstantController(unittest.TestCase):
    def tearDown(self):
        self.ctrl.shutdown()

    def ev(self, *e):
        self.ctrl._draft_q.put(e)
        settle(self.ctrl)

    def test_words_typed_during_speech_and_formatted(self):
        self.ctrl, f = make()
        self.ev("partial", "ад сто тридцать")
        self.assertEqual(f.text, "АД 130")                    # уже в поле, фраза не закончена
        self.ev("partial", "ад сто тридцать на восемьдесят пять")
        self.ev("final", 1, "ад сто тридцать на восемьдесят пять миллиметров ртутного столба точка")
        self.assertEqual(f.text, "АД 130/85 мм рт. ст.")
        self.ev("partial", "пульс семьдесят два")
        self.assertEqual(f.text, "АД 130/85 мм рт. ст. Пульс 72")
        self.assertEqual(self.ctrl.recognizer.calls, 0, "в режиме instant Whisper не нужен")

    def test_fillers_removed(self):
        self.ctrl, f = make()
        self.ev("final", 1, "ммм печень угу не увеличена")
        self.assertEqual(f.text, "Печень не увеличена")

    def test_command_erases_draft_and_runs(self):
        self.ctrl, f = make()
        self.ev("final", 1, "печень не увеличена")
        self.ev("partial", "удали")
        self.ev("final", 2, "удали слово")
        self.assertEqual(f.text, "Печень не ")

    def test_held_when_own_window_focused(self):
        self.ctrl, f = make()
        f.self_focused = True
        self.ev("partial", "печень")
        self.ev("final", 1, "печень не увеличена")
        self.assertEqual(f.text, "")
        f.self_focused = False
        self.ctrl.insert_held()
        self.assertTrue(wait_for(lambda: f.text == "Печень не увеличена"))

    def test_window_change_keeps_old_text(self):
        self.ctrl, f = make()
        self.ev("final", 1, "печень не увеличена")
        f.window = 2
        f.text = ""                                        # другое окно — пустое поле
        self.ev("final", 2, "селезёнка")
        self.assertEqual(f.text.strip(), "селезёнка")
        self.assertNotIn("Печень", f.text)

    def test_hybrid_fix_replaces_last_phrase(self):
        self.ctrl, f = make("hybrid", whisper="печень не увеличена")
        self.ctrl._seg_counter = 0
        self.ev("final", 1, "печень не увеличен")
        self.ev("partial", "селезёнка")
        self.ev("fix", 1, "печень не увеличена")
        self.assertEqual(f.text, "Печень не увеличена селезёнка")

    def test_end_to_end_audio_types_before_phrase_ends(self):
        self.ctrl, f = make(phrase="печень не увеличена точка")
        ctrl = self.ctrl
        ctrl.remote_record(True, "continuous")
        t = np.arange(int(SR * 2.0)) / SR
        voice = (0.3 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
        for i in range(0, len(voice), 480):
            ctrl.feed_mobile_audio(voice[i:i + 480])
            time.sleep(0.004)
        speaking_text = f.text
        ctrl.feed_mobile_audio(np.zeros(SR, dtype=np.int16))      # пауза → конец фразы
        ctrl.remote_record(False)
        self.assertTrue(wait_for(lambda: f.text == "Печень не увеличена."), f.text)
        self.assertTrue(speaking_text.startswith("Печень"), f"во время речи в поле: {speaking_text!r}")


if __name__ == "__main__":
    unittest.main()
