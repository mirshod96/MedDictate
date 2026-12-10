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
            t = tun.CloudflaredTunnel("http://127.0.0.1:5555", Path(d) / "bin", configured_binary=str(fake),
                                      on_url=lambda url, status: seen.append((url, status)))
            t.start()
            self.assertTrue(wait_for(lambda: t.url is not None, timeout=5), seen)
            self.assertEqual(t.url, "https://quiet-river-1234.trycloudflare.com")
            self.assertIn("--url http://127.0.0.1:5555", args_file.read_text())
            self.assertIn("--no-autoupdate", args_file.read_text())
            t.stop()
            self.assertTrue(wait_for(lambda: t.status == "выключено", timeout=8))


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


if __name__ == "__main__":
    unittest.main()
