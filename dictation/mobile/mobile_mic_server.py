"""Mobile Mic Bridge: смартфон как беспроводной микрофон и пульт диктовки по локальной Wi-Fi сети.

    https://<IP-ПК>:8443/#t=<одноразовый токен>   ← этот адрес зашит в QR-код

* HTTPS обязателен: мобильные браузеры дают доступ к микрофону (getUserMedia) только в
  защищённом контексте. При первом запуске создаётся самоподписанный сертификат (ECDSA P-256)
  с IP-адресами ПК в SubjectAltName.
* Сопряжение одноразовое: токен из QR или 6-значный PIN с экрана ПК обменивается на ключ
  сессии, после чего токен и PIN сразу меняются. Неверные PIN ограничены по числу попыток.
  Токен передаётся во фрагменте URL (#t=…), поэтому не попадает в HTTP-запросы и журналы.
* Подключения принимаются только из частных сетей (192.168.x, 10.x, 172.16–31.x).
  WebSocket проверяет Origin. Одновременно активен один телефон.
* Аудио: двоичные WebSocket-кадры PCM int16 LE, 16 кГц, моно. Кадры идут прямо в ту же
  очередь VAD → Whisper → команды → вставка, что и звук локального микрофона.

Протокол (JSON-сообщения):
  телефон → ПК:  {"type":"rec","state":"start"|"stop","mode":"ptt"|"toggle"}
                 {"type":"cmd","id":"period"}   {"type":"macro","id":3}   {"type":"ping"}
  ПК → телефон:  {"type":"config",...}  {"type":"status",...}  {"type":"recording","on":bool}
                 {"type":"text","text":...} {"type":"error","message":...} {"type":"pong"}
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from ..config import MobileConfig

log = logging.getLogger(__name__)

CLIENT_HTML = Path(__file__).with_name("mobile_client.html")
MAX_AUDIO_FRAME = 64 * 1024          # байт в одном двоичном сообщении (~2 с звука)
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_REPLACED = 4001


# ======================================================================================
# Сеть и сертификат
# ======================================================================================
def detect_local_ips() -> list:
    """Частные IPv4-адреса ПК. Первым идёт адрес интерфейса с маршрутом по умолчанию."""
    ips: list = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))           # пакеты не отправляются — только выбор маршрута
            ips.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.append(info[4][0])
    except OSError:
        pass
    result = []
    for ip in ips:
        addr = ipaddress.ip_address(ip)
        if addr.is_private and not addr.is_loopback and ip not in result:
            result.append(ip)
    return result or ["127.0.0.1"]


def _cert_is_usable(cert_path: Path, ips: list) -> bool:
    from cryptography import x509
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        cert_ips = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
        expires = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
        return set(ips) <= cert_ips and expires > datetime.now(timezone.utc) + timedelta(days=7)
    except Exception:
        return False


def ensure_certificate(cert_dir: Path, ips: list) -> tuple:
    """Создаёт (или переиспользует) самоподписанный сертификат для HTTPS/WSS.

    Срок — 825 дней (максимум, который принимают iOS/macOS для серверных сертификатов).
    Если IP-адрес ПК сменился, сертификат создаётся заново.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = cert_dir / "mobile_mic_cert.pem", cert_dir / "mobile_mic_key.pem"
    if cert_path.exists() and key_path.exists() and _cert_is_usable(cert_path, ips):
        return cert_path, key_path

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "MedDictate Mobile Mic"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "MedDictate (local network)"),
    ])
    san = [x509.DNSName("localhost")] + [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ips]
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                     crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    log.info("Создан сертификат HTTPS для %s", ", ".join(ips))
    return cert_path, key_path


def cert_fingerprint(cert_path: Path) -> str:
    """SHA-256 отпечаток: врач может сверить его на экране предупреждения в браузере телефона."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    der = x509.load_pem_x509_certificate(cert_path.read_bytes()).public_bytes(Encoding.DER)
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


# ======================================================================================
# Сервер
# ======================================================================================
class MobileMicServer:
    """HTTPS + WebSocket сервер в фоновом потоке со своим asyncio-циклом.

    Как «приёмник» событий контроллера (UiSink) пересылает на телефон статус,
    распознанный текст и состояние записи.
    """

    def __init__(self, cfg: MobileConfig, controller, base_dir: Path):
        self.cfg = cfg
        self.ctrl = controller
        self.ips = [cfg.host_ip] if cfg.host_ip else detect_local_ips()
        self.ip = self.ips[0]
        self.port = cfg.port
        if cfg.cert_file and cfg.key_file:
            self.cert_path, self.key_path = Path(cfg.cert_file), Path(cfg.key_file)
        else:
            self.cert_path, self.key_path = ensure_certificate(base_dir / cfg.cert_dir, self.ips)
        self.fingerprint = cert_fingerprint(self.cert_path)

        self._lock = threading.Lock()
        self._pair_token = ""
        self._pin = ""
        self._pin_failures = 0
        self._sessions: dict = {}               # ключ сессии → время истечения
        self._ws = None                         # активный WebSocket телефона
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._server = None
        self._thread: Optional[threading.Thread] = None
        self.on_pairing_changed: Optional[Callable[[], None]] = None
        self.on_phone_changed: Optional[Callable[[bool, str], None]] = None
        self.running = False
        self.rotate_pairing()
        self.app = self._build_app()

    # --- сопряжение ----------------------------------------------------------------------
    @property
    def origin(self) -> str:
        return f"https://{self.ip}:{self.port}"

    @property
    def pairing_url(self) -> str:
        return f"{self.origin}/#t={self._pair_token}"

    @property
    def pin(self) -> str:
        return self._pin

    @property
    def failed(self) -> bool:
        """Поток сервера завершился (например, порт занят)."""
        return self._thread is not None and not self._thread.is_alive()

    @property
    def phone_connected(self) -> bool:
        return self._ws is not None

    def rotate_pairing(self) -> None:
        with self._lock:
            self._pair_token = secrets.token_urlsafe(16)
            self._pin = f"{secrets.randbelow(10**6):06d}"
            self._pin_failures = 0
        if self.on_pairing_changed:
            self.on_pairing_changed()

    def revoke_all(self) -> None:
        """Отключить все телефоны: сессии аннулируются, нужен новый QR/PIN."""
        with self._lock:
            self._sessions.clear()
        self._call_soon(self._close_ws(WS_CLOSE_UNAUTHORIZED, "revoked"))
        self.rotate_pairing()

    def _try_pair(self, token: Optional[str], pin: Optional[str]) -> Optional[str]:
        with self._lock:
            ok = False
            if token:
                ok = secrets.compare_digest(token.encode(), self._pair_token.encode())
            elif pin:
                ok = secrets.compare_digest(pin.strip().encode(), self._pin.encode())
                if not ok:
                    self._pin_failures += 1
            if not ok:
                if self._pin_failures >= self.cfg.max_pin_attempts:
                    log.warning("Превышено число попыток ввода PIN — PIN заменён")
                    self._pin = f"{secrets.randbelow(10**6):06d}"
                    self._pin_failures = 0
                    rotated = True
                else:
                    rotated = False
            else:
                rotated = True
                session = secrets.token_urlsafe(32)
                self._sessions[session] = time.time() + self.cfg.session_ttl_hours * 3600
                self._pair_token = secrets.token_urlsafe(16)          # одноразовость
                self._pin = f"{secrets.randbelow(10**6):06d}"
                self._pin_failures = 0
        if rotated and self.on_pairing_changed:
            self.on_pairing_changed()
        return session if ok else None

    def _session_valid(self, session: Optional[str]) -> bool:
        if not session:
            return False
        with self._lock:
            now = time.time()
            for key in [k for k, exp in self._sessions.items() if exp < now]:
                del self._sessions[key]
            return any(secrets.compare_digest(session.encode(), k.encode()) for k in self._sessions)

    def _client_allowed(self, host: Optional[str]) -> bool:
        if self.cfg.allow_public_ips:
            return True
        try:
            addr = ipaddress.ip_address(host or "")
        except ValueError:
            return False
        return addr.is_private or addr.is_loopback

    # --- FastAPI-приложение --------------------------------------------------------------
    def _security_headers(self) -> dict:
        return {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Permissions-Policy": "microphone=(self)",
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self' 'unsafe-inline' blob:; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                f"connect-src 'self' wss://{self.ip}:{self.port}; frame-ancestors 'none'"
            ),
        }

    def _build_app(self):
        # типы Request/WebSocket импортированы на уровне модуля: FastAPI разрешает аннотации по globals()
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        @app.middleware("http")
        async def lan_only(request: Request, call_next):
            host = request.client.host if request.client else None
            if not self._client_allowed(host):
                return JSONResponse({"error": "forbidden"}, status_code=403)
            response = await call_next(request)
            for k, v in self._security_headers().items():
                response.headers.setdefault(k, v)
            return response

        @app.get("/")
        async def index():
            return HTMLResponse(CLIENT_HTML.read_text(encoding="utf-8"))

        @app.get("/api/health")
        async def health():
            return {"ok": True}

        @app.post("/api/pair")
        async def pair(request: Request):
            try:
                body = await request.json()
            except Exception:
                body = {}
            session = self._try_pair(body.get("token"), body.get("pin"))
            if session is None:
                await asyncio.sleep(0.8)                  # замедляем перебор
                return JSONResponse({"error": "invalid"}, status_code=401)
            log.info("Смартфон сопряжён (%s)", request.client.host if request.client else "?")
            return {"session": session, "ttl_hours": self.cfg.session_ttl_hours}

        @app.websocket("/ws")
        async def ws_endpoint(ws: WebSocket):
            host = ws.client.host if ws.client else None
            origin = ws.headers.get("origin")
            allowed_origins = {f"https://{ip}:{self.port}" for ip in self.ips} | {f"https://localhost:{self.port}"}
            if not self._client_allowed(host) or (origin and origin not in allowed_origins):
                await ws.close(code=1008)                     # отказ на этапе рукопожатия
                return
            await ws.accept()
            self._loop = asyncio.get_running_loop()      # цикл, в который другие потоки шлют сообщения
            if not self._session_valid(ws.query_params.get("s")):
                # код 4401 → страница телефона забудет ключ и попросит заново сканировать QR / ввести PIN
                await ws.close(code=WS_CLOSE_UNAUTHORIZED)
                return
            old, self._ws = self._ws, ws
            if old is not None:
                try:
                    await old.close(code=WS_CLOSE_REPLACED)
                except Exception:
                    pass
            self._phone_changed(True, host or "")
            await self._send(ws, self._config_message())
            try:
                while True:
                    msg = await ws.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    if msg.get("bytes") is not None:
                        self._on_audio(msg["bytes"])
                    elif msg.get("text") is not None:
                        await self._on_text(ws, msg["text"])
            except WebSocketDisconnect:
                pass
            except Exception:
                log.exception("Ошибка WebSocket смартфона")
            finally:
                if self._ws is ws:
                    self._ws = None
                    self._phone_changed(False, host or "")

        return app

    # --- обработка сообщений телефона ----------------------------------------------------
    def _on_audio(self, data: bytes) -> None:
        if not data or len(data) > MAX_AUDIO_FRAME or len(data) % 2:
            return
        pcm = np.frombuffer(data, dtype="<i2").astype(np.int16)
        self.ctrl.feed_mobile_audio(pcm)

    async def _on_text(self, ws, text: str) -> None:
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            return
        kind = msg.get("type")
        if kind == "ping":
            await self._send(ws, {"type": "pong"})
        elif kind == "rec":
            on = msg.get("state") == "start"
            mode = "toggle" if msg.get("mode") == "toggle" else "ptt"
            # контроллер синхронно включает запись до чтения следующих аудиокадров
            self.ctrl.remote_record(on, mode)
        elif kind == "cmd":
            self.ctrl.run_quick_command(str(msg.get("id", "")))
        elif kind == "macro":
            try:
                self.ctrl.run_macro(int(msg.get("id")))
            except (TypeError, ValueError):
                pass
        elif kind == "hello":
            await self._send(ws, self._config_message())

    def _config_message(self) -> dict:
        snap = self.ctrl.snapshot()
        return {
            "type": "config",
            "profile": snap.get("profile"),
            "status": snap.get("status"),
            "detail": snap.get("detail", ""),
            "source": snap.get("source"),
            "recording": snap.get("recording", False),
            "commands": self.ctrl.quick_commands(),
            "macros": self.ctrl.list_macros(),
        }

    def _phone_changed(self, connected: bool, host: str) -> None:
        log.info("Смартфон %s", "подключён" if connected else "отключён")
        try:
            self.ctrl.phone_state(connected, host)
        except Exception:
            log.exception("Ошибка обработки подключения телефона")
        if self.on_phone_changed:
            self.on_phone_changed(connected, host)

    # --- отправка на телефон (потокобезопасно) -------------------------------------------
    @staticmethod
    async def _send(ws, msg: dict) -> None:
        try:
            await ws.send_text(json.dumps(msg, ensure_ascii=False))
        except Exception:
            pass

    async def _send_current(self, msg: dict) -> None:
        if self._ws is not None:
            await self._send(self._ws, msg)

    async def _close_ws(self, code: int, reason: str) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                pass

    def _call_soon(self, coro) -> None:
        if self._loop is not None and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self._loop)
        else:
            coro.close()

    def push(self, msg: dict) -> None:
        if self._ws is not None:
            self._call_soon(self._send_current(msg))

    # --- UiSink: события контроллера → телефон -------------------------------------------
    def status(self, status: str, detail: str = "") -> None:
        self.push({"type": "status", "status": status, "detail": detail})

    def preview(self, text: str) -> None:
        self.push({"type": "text", "text": text})

    def partial(self, text: str) -> None:
        self.push({"type": "partial", "text": text})

    def profiles(self, names: list, active: str) -> None:
        if self._ws is not None:
            self.push(self._config_message())

    def error(self, message: str) -> None:
        self.push({"type": "error", "message": message})

    def recording(self, on: bool, source: str) -> None:
        self.push({"type": "recording", "on": bool(on and source == "mobile")})

    def source(self, source: str) -> None:
        self.push({"type": "source", "source": source})

    # --- запуск/остановка ----------------------------------------------------------------
    def start(self) -> None:
        import uvicorn

        class _ThreadServer(uvicorn.Server):
            def install_signal_handlers(self) -> None:   # сигналы обрабатывает основной поток (Qt)
                pass

        config = uvicorn.Config(
            self.app, host=self.cfg.bind, port=self.port,
            ssl_certfile=str(self.cert_path), ssl_keyfile=str(self.key_path),
            log_level="warning", access_log=False, lifespan="off",
            log_config=None,          # своя настройка логов uvicorn ломается в оконной сборке без консоли
            ws_max_size=MAX_AUDIO_FRAME * 2, ws_ping_interval=15, ws_ping_timeout=20,
        )
        self._server = _ThreadServer(config)

        def run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                self.running = True
                loop.run_until_complete(self._server.serve())
            except Exception:
                log.exception("Сервер мобильного микрофона остановлен с ошибкой")
            finally:
                self.running = False
                loop.close()

        self._thread = threading.Thread(target=run, name="mobile-mic-server", daemon=True)
        self._thread.start()
        log.info("Mobile Mic Bridge: %s (PIN показан в окне подключения)", self.origin)

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3)


def make_qr_image(text: str, box_size: int = 8) -> Any:
    """QR-код как PIL.Image (RGB)."""
    import qrcode
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=box_size, border=2)
    qr.add_data(text)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")
