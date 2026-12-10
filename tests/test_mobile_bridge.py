"""Тесты Mobile Mic Bridge: сертификат, сопряжение, WebSocket и сквозной путь
«PCM со смартфона → VAD → распознавание → команды → вставка» (без модели и GUI).

    pip install httpx   # для fastapi.testclient
    python -m unittest discover -s tests -v
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from dictation.config import AppConfig, MobileConfig  # noqa: E402
from dictation.controller import DictationController  # noqa: E402
from dictation.mobile import mobile_mic_server as mms  # noqa: E402
from dictation.platforms.base import PlatformAPI  # noqa: E402

SR = 16000


class FakePlatform(PlatformAPI):
    name = "fake"

    def __init__(self):
        self.out = []

    def paste_text(self, text, cfg):
        self.out.append(text)

    def type_text(self, text, cfg):
        self.out.append(text)

    def send_key(self, name):
        self.out.append(f"<{name}>")

    def create_hotkeys(self, cfg, **cb):
        class _Dummy:
            def start(self): ...
            def stop(self): ...
        return _Dummy()


class FakeRecognizer:
    loaded = True

    def __init__(self, text):
        self.text, self.calls = text, 0

    def load(self): ...
    def close(self): ...

    def count_tokens(self, t):
        return len(t) // 3

    def transcribe(self, audio, prompt=None, hotwords=None, fast=False):
        self.calls += 1
        return self.text


def tone(sec, amp=0.3):
    t = np.arange(int(SR * sec)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def make_stack(tmp: Path, text="печень не увеличена точка"):
    cfg = AppConfig.load(ROOT / "config.json")
    cfg.audio.source = "mobile"
    cfg.audio.vad_backend = "energy"           # детерминированно для синтетического тона
    cfg.audio.ptt_tail_ms = 0
    cfg.mobile.allow_public_ips = True         # клиент TestClient — «testclient», не IP
    cfg.mobile.cert_dir = str(tmp / "certs")
    cfg.insertion.guard_window_change = False
    platform = FakePlatform()
    ctrl = DictationController(cfg, platform)
    ctrl.recognizer = FakeRecognizer(text)
    server = mms.MobileMicServer(cfg.mobile, ctrl, tmp)
    ctrl.add_sink(server)
    ctrl.start()
    assert wait_for(lambda: ctrl.snapshot()["status"] == "ready"), ctrl.snapshot()
    return cfg, platform, ctrl, server


class TestCertificate(unittest.TestCase):
    def test_generate_reuse_regenerate(self):
        with tempfile.TemporaryDirectory() as d:
            cert, key = mms.ensure_certificate(Path(d), ["192.168.1.20"])
            self.assertTrue(cert.exists() and key.exists())
            first = cert.read_bytes()
            mms.ensure_certificate(Path(d), ["192.168.1.20"])
            self.assertEqual(first, cert.read_bytes(), "сертификат должен переиспользоваться")
            mms.ensure_certificate(Path(d), ["192.168.1.20", "10.0.0.5"])
            self.assertNotEqual(first, cert.read_bytes(), "новый IP → новый сертификат")
            self.assertTrue(mms._cert_is_usable(cert, ["10.0.0.5"]))
            self.assertEqual(len(mms.cert_fingerprint(cert).split(":")), 32)

    def test_local_ips(self):
        ips = mms.detect_local_ips()
        self.assertTrue(ips)

    def test_qr(self):
        img = mms.make_qr_image("https://192.168.1.20:8443/#t=abc")
        self.assertGreater(img.width, 50)


class TestPairing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.platform, self.ctrl, self.server = make_stack(Path(self.tmp.name))
        self.client = TestClient(self.server.app)

    def tearDown(self):
        self.ctrl.shutdown()
        self.tmp.cleanup()

    def test_index_headers(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("MedDictate", r.text)
        self.assertIn("connect-src", r.headers["content-security-policy"])
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_token_is_one_time(self):
        from urllib.parse import parse_qs, urlparse
        token = parse_qs(urlparse(self.server.pairing_url).fragment)["t"][0]
        r1 = self.client.post("/api/pair", json={"token": token})
        self.assertEqual(r1.status_code, 200)
        self.assertIn("session", r1.json())
        r2 = self.client.post("/api/pair", json={"token": token})
        self.assertEqual(r2.status_code, 401)

    def test_pin_and_bruteforce_rotation(self):
        pin = self.server.pin
        wrong = "000000" if pin != "000000" else "111111"
        for _ in range(self.cfg.mobile.max_pin_attempts):
            self.assertEqual(self.client.post("/api/pair", json={"pin": wrong}).status_code, 401)
        self.assertNotEqual(self.server.pin, pin, "после лимита попыток PIN меняется")
        ok = self.client.post("/api/pair", json={"pin": self.server.pin})
        self.assertEqual(ok.status_code, 200)

    def test_ws_rejects_bad_session(self):
        with self.assertRaises(WebSocketDisconnect) as ctx:
            with self.client.websocket_connect("/ws?s=bad") as ws:
                ws.receive_text()
        self.assertEqual(ctx.exception.code, mms.WS_CLOSE_UNAUTHORIZED)

    def test_ws_rejects_foreign_origin(self):
        session = self.client.post("/api/pair", json={"pin": self.server.pin}).json()["session"]
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(f"/ws?s={session}", headers={"origin": "https://evil.example"}) as ws:
                ws.receive_text()

    def test_lan_only(self):
        server = mms.MobileMicServer(MobileConfig(cert_dir="certs"), self.ctrl, Path(self.tmp.name))
        self.assertTrue(server._client_allowed("192.168.0.15"))
        self.assertTrue(server._client_allowed("10.1.2.3"))
        self.assertFalse(server._client_allowed("8.8.8.8"))
        self.assertFalse(server._client_allowed("testclient"))


class TestEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.platform, self.ctrl, self.server = make_stack(Path(self.tmp.name))
        self.client = TestClient(self.server.app)
        self.session = self.client.post("/api/pair", json={"pin": self.server.pin}).json()["session"]

    def tearDown(self):
        self.ctrl.shutdown()
        self.tmp.cleanup()

    def _messages_until(self, ws, kind, limit=20):
        for _ in range(limit):
            msg = json.loads(ws.receive_text())
            if msg["type"] == kind:
                return msg
        raise AssertionError(f"нет сообщения {kind}")

    def test_phone_audio_to_insertion(self):
        with self.client.websocket_connect(f"/ws?s={self.session}") as ws:
            config = self._messages_until(ws, "config")
            self.assertTrue(config["macros"] and config["commands"])
            ws.send_text(json.dumps({"type": "rec", "state": "start", "mode": "ptt"}))
            self.assertTrue(wait_for(lambda: self.ctrl.recording))
            pcm = np.concatenate([np.zeros(SR // 5, np.int16), tone(1.0), np.zeros(SR // 5, np.int16)])
            for i in range(0, len(pcm), 1600):                 # кадры по 100 мс, как шлёт телефон
                ws.send_bytes(pcm[i:i + 1600].astype("<i2").tobytes())
            ws.send_text(json.dumps({"type": "rec", "state": "stop"}))
            self.assertTrue(wait_for(lambda: self.platform.out), "текст не вставлен")
            self.assertEqual(self.platform.out[0], "Печень не увеличена.")
            msg = self._messages_until(ws, "text")
            self.assertEqual(msg["text"], "Печень не увеличена.")

    def test_quick_command_and_macro(self):
        with self.client.websocket_connect(f"/ws?s={self.session}") as ws:
            config = self._messages_until(ws, "config")
            ws.send_text(json.dumps({"type": "cmd", "id": "delete_word"}))
            macro = next(m for m in config["macros"] if m["title"] == "Жалобы")
            ws.send_text(json.dumps({"type": "macro", "id": macro["id"]}))
            self.assertTrue(wait_for(lambda: len(self.platform.out) >= 2))
            self.assertEqual(self.platform.out[0], "<delete_word>")
            # после удаления слова курсор не в начале строки → раздел начинается с новой строки
            self.assertEqual(self.platform.out[1], "\nЖАЛОБЫ: ")

    def test_disconnect_stops_recording(self):
        with self.client.websocket_connect(f"/ws?s={self.session}") as ws:
            self._messages_until(ws, "config")
            ws.send_text(json.dumps({"type": "rec", "state": "start", "mode": "toggle"}))
            self.assertTrue(wait_for(lambda: self.ctrl.recording))
        self.assertTrue(wait_for(lambda: not self.ctrl.recording), "запись должна остановиться")

    def test_live_preview_reaches_phone(self):
        self.ctrl.PREVIEW_INTERVAL_S = 0.2
        self.ctrl.recognizer.text = "Ммм печень не"
        with self.client.websocket_connect(f"/ws?s={self.session}") as ws:
            self._messages_until(ws, "config")
            ws.send_text(json.dumps({"type": "rec", "state": "start", "mode": "toggle"}))
            self.assertTrue(wait_for(lambda: self.ctrl.recording))
            pcm = tone(1.5)                                      # говорим без паузы — фраза не закончена
            for i in range(0, len(pcm), 1600):
                ws.send_bytes(pcm[i:i + 1600].astype("<i2").tobytes())
            msg = self._messages_until(ws, "partial", limit=60)
            while not msg["text"]:
                msg = self._messages_until(ws, "partial", limit=60)
            self.assertEqual(msg["text"], "печень не")              # слово-паразит убрано и в предпросмотре
            self.assertEqual(self.platform.out, [], "предпросмотр не должен вставлять текст")
            ws.send_text(json.dumps({"type": "rec", "state": "stop"}))

    def test_live_insert_types_while_speaking_and_fixes_at_end(self):
        """Живой ввод: слова появляются в поле во время речи, в конце — точная правка Backspace."""
        self._live_scenario(speech_s=3.0, word_s=0.55)

    def test_live_insert_short_phrase(self):
        """Короткая фраза (~1,6 с), как обычно диктуют врачи: текст тоже появляется до паузы."""
        self._live_scenario(speech_s=1.6, word_s=0.35)

    def _live_scenario(self, speech_s: float, word_s: float):
        field = []                                            # имитация текстового поля

        def paste(text, cfg):
            field.extend(text)

        def key(name):
            if name == "backspace" and field:
                field.pop()
            elif name != "backspace":
                field.extend(f"<{name}>")

        self.platform.paste_text, self.platform.send_key = paste, key
        words = "печень не увеличена контуры ровные".split()

        class Growing:
            loaded, device_info = True, "fake"
            def load(self): ...
            def close(self): ...
            def count_tokens(self, t): return len(t) // 3
            def transcribe(self, audio, prompt=None, hotwords=None, fast=False):
                dur = len(audio) / SR
                if dur >= speech_s + 0.3:                     # окончательный вариант фразы (с паузой в конце)
                    return "печень не увеличена запятая контуры ровные точка"
                return " ".join(words[:max(1, int(dur / word_s))])

        self.ctrl.recognizer = Growing()
        typed_before_end = ""
        with self.client.websocket_connect(f"/ws?s={self.session}") as ws:
            self._messages_until(ws, "config")
            ws.send_text(json.dumps({"type": "rec", "state": "start", "mode": "toggle"}))
            self.assertTrue(wait_for(lambda: self.ctrl.recording))
            pcm = tone(speech_s)
            for i in range(0, len(pcm), 1600):                # 100 мс звука — как телефон, в реальном темпе
                ws.send_bytes(pcm[i:i + 1600].astype("<i2").tobytes())
                time.sleep(0.1)
            typed_before_end = "".join(field)                 # что уже напечатано, пока фраза не закончена
            silence = np.zeros(int(SR * 0.9), np.int16)
            for i in range(0, len(silence), 1600):
                ws.send_bytes(silence[i:i + 1600].astype("<i2").tobytes())
            self.assertTrue(wait_for(lambda: "".join(field).endswith("."), timeout=8), "".join(field))
            ws.send_text(json.dumps({"type": "rec", "state": "stop"}))
        self.assertTrue(typed_before_end.startswith("Печень"),
                        f"во время речи в поле ничего не появилось: {typed_before_end!r}")
        self.assertEqual("".join(field), "Печень не увеличена, контуры ровные.")

    def test_desktop_hotkey_tells_phone(self):
        with self.client.websocket_connect(f"/ws?s={self.session}") as ws:
            self._messages_until(ws, "config")
            self.ctrl.on_toggle()                                 # хоткей на ПК
            self.assertTrue(self._messages_until(ws, "recording")["on"])
            self.ctrl.on_toggle()
            self.assertFalse(self._messages_until(ws, "recording")["on"])


if __name__ == "__main__":
    unittest.main()


class TestInsertionBlocked(unittest.TestCase):
    """Текст не должен «пропадать молча»: нет разрешения или курсор в окне самого MedDictate."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.platform, self.ctrl, self.server = make_stack(Path(self.tmp.name),
                                                                    text="печень не увеличена точка")
        self.events = []

        class Sink:
            def __getattr__(s, name):
                return lambda *a: self.events.append((name, a))
        self.ctrl.add_sink(Sink())

    def tearDown(self):
        self.ctrl.shutdown()
        self.tmp.cleanup()

    def _dictate(self):
        self.ctrl.set_source("mobile")
        self.ctrl.remote_record(True, "ptt")
        self.ctrl.feed_mobile_audio(np.concatenate([np.zeros(SR // 5, np.int16), tone(1.0),
                                                    np.zeros(SR // 5, np.int16)]))
        self.ctrl.remote_record(False)

    def test_no_permission_holds_text_and_explains(self):
        self.platform.can_insert = lambda: False
        self._dictate()
        self.assertTrue(wait_for(lambda: any(n == "held" and a == (True,) for n, a in self.events), timeout=6))
        self.assertEqual(self.platform.out, [], "без разрешения ничего не посылаем")
        errors = [a[0] for n, a in self.events if n == "error"]
        self.assertTrue(any("Универсальный доступ" in e for e in errors), errors)
        self.assertTrue(any(n == "permission_needed" for n, a in self.events))
        self.assertIn(("preview", ("Печень не увеличена.",)), self.events, "текст виден на телефоне/панели")
        self.platform.can_insert = lambda: True                  # разрешение выдали → кнопка ⤓
        self.ctrl.insert_held()
        self.assertTrue(wait_for(lambda: self.platform.out == ["Печень не увеличена."]))

    def test_own_window_focused_holds_text(self):
        self.platform.is_self_focused = lambda: True
        self._dictate()
        self.assertTrue(wait_for(lambda: any(n == "held" for n, a in self.events), timeout=6))
        self.assertEqual(self.platform.out, [])
        self.assertTrue(any("Курсор не в поле" in a[0] for n, a in self.events if n == "error"))


class TestSlowComputer(unittest.TestCase):
    def test_slow_recognition_disables_live_and_warns(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, platform, ctrl, server = make_stack(Path(d), text="печень")
            events = []

            class Sink:
                def __getattr__(s, name):
                    return lambda *a: events.append((name, a))
            ctrl.add_sink(Sink())
            for _ in range(3):
                ctrl._track_speed(elapsed=9.0, dur=6.0)          # 1.5 с на 1 с речи
            self.assertTrue(ctrl._slow)
            self.assertEqual(sum(1 for n, a in events if n == "error" and "медленно" in a[0]), 1, "одно сообщение")
            ctrl._track_speed(elapsed=1.0, dur=6.0)
            self.assertTrue(ctrl._slow, "не переключается туда-сюда")
            ctrl.shutdown()
