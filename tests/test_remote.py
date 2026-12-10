"""Подключение через интернет: туннель cloudflared, сквозное шифрование, запрет PIN из интернета."""
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from starlette.websockets import WebSocketDisconnect  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from dictation.mobile import tunnel as tun  # noqa: E402
from dictation.mobile.mobile_mic_server import E2E, E2E_AUDIO, E2E_JSON, b64url_decode  # noqa: E402
from tests.test_mobile_bridge import SR, make_stack, tone, wait_for  # noqa: E402


class TestTunnelHelpers(unittest.TestCase):
    def test_checksums_from_release_body(self):
        body = ("### SHA256 Checksums:\n```\n"
                "cloudflared-darwin-arm64.tgz: " + "a" * 64 + "\n"
                "cloudflared-windows-amd64.exe: " + "b" * 64 + "\n```")
        sums = tun.parse_checksums(body)
        self.assertEqual(sums["cloudflared-darwin-arm64.tgz"], "a" * 64)
        self.assertEqual(sums["cloudflared-windows-amd64.exe"], "b" * 64)

    def test_asset_name_matches_release(self):
        self.assertIn(tun.asset_name(), {"cloudflared-darwin-arm64.tgz", "cloudflared-darwin-amd64.tgz",
                                         "cloudflared-windows-amd64.exe", "cloudflared-linux-amd64",
                                         "cloudflared-linux-arm64"})

    @unittest.skipIf(sys.platform == "win32", "скрипт-заглушка для POSIX")
    def test_tunnel_reports_public_url(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "cloudflared"
            args_file = Path(d) / "args.txt"
            fake.write_text("#!/bin/sh\n"
                            f'echo "$@" > "{args_file}"\n'
                            'echo "INF |  https://quiet-river-1234.trycloudflare.com  |"\n'
                            "sleep 30\n")
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            seen = []
            checked = []
            original = tun.wait_until_reachable
            tun.wait_until_reachable = lambda url, stop: checked.append(url) or True   # без интернета
            self.addCleanup(setattr, tun, "wait_until_reachable", original)
            t = tun.CloudflaredTunnel("http://127.0.0.1:5555", Path(d) / "bin", configured_binary=str(fake),
                                      on_url=lambda url, status: seen.append((url, status)))
            t.start()
            self.assertTrue(wait_for(lambda: t.url is not None, timeout=5), seen)
            self.assertEqual(t.url, "https://quiet-river-1234.trycloudflare.com")
            self.assertEqual(checked, ["https://quiet-river-1234.trycloudflare.com"], "адрес проверен до показа")
            self.assertTrue(any(u is None and "проверка" in st for u, st in seen), "сначала — статус проверки")
            self.assertIn("--url http://127.0.0.1:5555", args_file.read_text())
            self.assertIn("--no-autoupdate", args_file.read_text())
            t.stop()
            self.assertTrue(wait_for(lambda: t.status == "выключено", timeout=8))


class TestReachability(unittest.TestCase):
    def test_waits_until_dns_and_health_ok(self):
        import threading
        calls = {"dns": 0}

        def resolve(host):
            calls["dns"] += 1
            return [] if calls["dns"] < 3 else ["104.16.0.1"]        # запись появилась на 3-й попытке

        ok = tun.wait_until_reachable("https://a-b.trycloudflare.com", threading.Event(), deadline_s=20,
                                      resolve=resolve, probe=lambda h, ip: h == "a-b.trycloudflare.com")
        self.assertTrue(ok)
        self.assertEqual(calls["dns"], 3)

    def test_gives_up_and_stops(self):
        import threading
        stop = threading.Event()
        t0 = time.time()
        self.assertFalse(tun.wait_until_reachable("https://x.trycloudflare.com", stop, deadline_s=3,
                                                  resolve=lambda h: (_ for _ in ()).throw(OSError("no net")),
                                                  probe=lambda h, ip: True))
        self.assertLess(time.time() - t0, 6)
        stop.set()
        self.assertFalse(tun.wait_until_reachable("https://x.trycloudflare.com", stop, deadline_s=30,
                                                  resolve=lambda h: [], probe=lambda h, ip: True))

    def test_ssl_context_has_ca_bundle(self):
        ctx = tun.ssl_context()
        self.assertGreater(len(ctx.get_ca_certs()) + ctx.cert_store_stats()["x509_ca"], 0)


class TestRemoteAccess(unittest.TestCase):
    """Запросы через туннель имитируются: порт входа туннеля = порт тестового клиента (80)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.platform, self.ctrl, self.server = make_stack(Path(self.tmp.name),
                                                                    text="печень не увеличена точка")
        self.client = TestClient(self.server.app)
        self.server.tunnel_url = "https://quiet-river-1234.trycloudflare.com"

    def tearDown(self):
        self.server.tunnel_port = None
        self.ctrl.shutdown()
        self.tmp.cleanup()

    def _as_tunnel(self):
        self.server.tunnel_port = 80

    def _qr(self):
        frag = parse_qs(urlparse(self.server.pairing_url_for(remote=True)).fragment)
        return frag["t"][0], b64url_decode(frag["k"][0])

    def test_qr_has_key_and_tunnel_address(self):
        url = self.server.pairing_url_for(remote=True)
        self.assertTrue(url.startswith("https://quiet-river-1234.trycloudflare.com/#t="))
        self.assertEqual(len(self._qr()[1]), 32)
        self.server.tunnel_url = None
        self.assertIsNone(self.server.pairing_url_for(remote=True), "без туннеля QR для интернета нет")

    def test_pin_rejected_from_internet(self):
        self._as_tunnel()
        r = self.client.post("/api/pair", json={"pin": self.server.pin})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["error"], "pin_disabled")

    def test_unencrypted_session_rejected_from_internet(self):
        session = self.client.post("/api/pair", json={"pin": self.server.pin}).json()["session"]  # из LAN
        self._as_tunnel()
        with self.assertRaises(WebSocketDisconnect) as ctx:
            with self.client.websocket_connect(f"/ws?s={session}") as ws:
                ws.receive_bytes()
        self.assertEqual(ctx.exception.code, 4401)

    def test_encrypted_dictation_through_tunnel(self):
        self._as_tunnel()
        token, key = self._qr()
        session = self.client.post("/api/pair", json={"token": token}).json()["session"]
        e2e = E2E(key)
        headers = {"origin": self.server.tunnel_url}
        with self.client.websocket_connect(f"/ws?s={session}", headers=headers) as ws:
            kind, payload = e2e.open(ws.receive_bytes())          # сервер шлёт только шифрованные кадры
            config = json.loads(payload)
            self.assertEqual((kind, config["type"], config["encrypted"]), (E2E_JSON, "config", True))
            ws.send_text(json.dumps({"type": "rec", "state": "start", "mode": "ptt"}))   # открытый текст —
            time.sleep(0.3)                                                             # игнорируется
            self.assertFalse(self.ctrl.recording)
            ws.send_bytes(e2e.seal(E2E_JSON, b'{"type":"rec","state":"start","mode":"ptt"}'))
            self.assertTrue(wait_for(lambda: self.ctrl.recording))
            pcm = np.concatenate([np.zeros(SR // 5, np.int16), tone(1.0), np.zeros(SR // 5, np.int16)])
            for i in range(0, len(pcm), 1600):
                ws.send_bytes(e2e.seal(E2E_AUDIO, pcm[i:i + 1600].astype("<i2").tobytes()))
            ws.send_bytes(e2e.seal(E2E_JSON, b'{"type":"rec","state":"stop"}'))
            self.assertTrue(wait_for(lambda: self.platform.out, timeout=6))
            self.assertEqual("".join(self.platform.out), "Печень не увеличена.")

    def test_forged_frames_disconnect(self):
        self._as_tunnel()
        token, _key = self._qr()
        session = self.client.post("/api/pair", json={"token": token}).json()["session"]
        wrong = E2E(os.urandom(32))
        with self.client.websocket_connect(f"/ws?s={session}") as ws:
            ws.receive_bytes()
            with self.assertRaises(WebSocketDisconnect) as ctx:
                for _ in range(10):
                    ws.send_bytes(wrong.seal(E2E_JSON, b'{"type":"cmd","id":"period"}'))
                ws.receive_bytes()
            self.assertEqual(ctx.exception.code, 4401)
        self.assertEqual(self.platform.out, [], "подделанные команды не выполняются")


class TestRealTunnelIngress(unittest.TestCase):
    """Настоящий uvicorn на 127.0.0.1 и заголовки, которые добавляет cloudflared (X-Forwarded-For с
    публичным IP телефона). Ловит ошибки, которых не видно через TestClient."""

    def setUp(self):
        import asyncio
        import socket
        import threading
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg, self.platform, self.ctrl, self.server = make_stack(Path(self.tmp.name),
                                                                    text="печень не увеличена точка")
        self.server.cfg.allow_public_ips = False             # как в реальной конфигурации
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.server.tunnel_port = self.port
        self.server.tunnel_url = "https://quiet-river-1234.trycloudflare.com"
        self.uv = self.server._make_uvicorn(host="127.0.0.1", port=self.port)
        threading.Thread(target=lambda: asyncio.run(self.uv.serve()), daemon=True).start()
        self.assertTrue(wait_for(lambda: self.uv.started, timeout=10))
        self.cf = {"X-Forwarded-For": "213.230.100.7", "X-Forwarded-Proto": "https",
                   "Cf-Connecting-Ip": "213.230.100.7", "Host": "quiet-river-1234.trycloudflare.com"}

    def tearDown(self):
        self.uv.should_exit = True
        self.ctrl.shutdown()
        self.tmp.cleanup()

    def _http(self, path, body=None):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=dict(self.cf),
                                     data=json.dumps(body).encode() if body is not None else None)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_page_and_health_through_tunnel(self):
        status, body = self._http("/")
        self.assertEqual(status, 200, body[:200])
        self.assertIn(b"MedDictate", body)
        self.assertEqual(self._http("/api/health"), (200, b'{"ok":true}'))
        self.assertEqual(self._http("/api/pair", {"pin": self.server.pin})[0], 403)   # PIN из интернета — нет

    def test_full_encrypted_dictation_over_real_websocket(self):
        from websockets.sync.client import connect
        frag = parse_qs(urlparse(self.server.pairing_url_for(remote=True)).fragment)
        status, body = self._http("/api/pair", {"token": frag["t"][0]})
        self.assertEqual(status, 200, body)
        session = json.loads(body)["session"]
        e2e = E2E(b64url_decode(frag["k"][0]))
        headers = {k: v for k, v in self.cf.items() if k != "Host"}
        with connect(f"ws://127.0.0.1:{self.port}/ws?s={session}", additional_headers=headers,
                     origin=self.server.tunnel_url, open_timeout=5) as ws:
            kind, payload = e2e.open(ws.recv(timeout=5))
            self.assertEqual(json.loads(payload)["type"], "config")
            ws.send(e2e.seal(E2E_JSON, b'{"type":"rec","state":"start","mode":"ptt"}'))
            self.assertTrue(wait_for(lambda: self.ctrl.recording))
            pcm = np.concatenate([np.zeros(SR // 5, np.int16), tone(1.0), np.zeros(SR // 5, np.int16)])
            for i in range(0, len(pcm), 1600):
                ws.send(e2e.seal(E2E_AUDIO, pcm[i:i + 1600].astype("<i2").tobytes()))
            ws.send(e2e.seal(E2E_JSON, b'{"type":"rec","state":"stop"}'))
            self.assertTrue(wait_for(lambda: self.platform.out, timeout=6))
        self.assertEqual("".join(self.platform.out), "Печень не увеличена.")


if __name__ == "__main__":
    unittest.main()
