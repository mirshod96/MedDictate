"""Подключение смартфона через интернет, когда телефон и компьютер в разных сетях.

Используется Cloudflare Tunnel (`cloudflared`): компьютер сам устанавливает исходящее
соединение с Cloudflare и получает публичный адрес https://<слова>.trycloudflare.com.
Не нужны белый IP, настройка роутера, проброс портов. Сертификат настоящий, поэтому
браузер телефона не показывает предупреждений.

Приватность: Cloudflare расшифровывает HTTPS на своей стороне, поэтому аудио и текст
дополнительно шифруются сквозным ключом из QR-кода (см. e2e в mobile_mic_server.py):
Cloudflare видит только зашифрованные данные.

Программа `cloudflared` скачивается при первом включении с официальной страницы релизов
Cloudflare на GitHub. Перед запуском её SHA-256 сверяется с суммой из описания релиза.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

RELEASE_API = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"
MANUAL_HINT = ("не удалось скачать cloudflared (нет доступа к GitHub?). Установите вручную: "
               "macOS — `brew install cloudflared`, Windows — `winget install Cloudflare.cloudflared`, "
               "затем снова включите «Через интернет»")
_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def asset_name() -> str:
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        return "cloudflared-darwin-arm64.tgz" if machine == "arm64" else "cloudflared-darwin-amd64.tgz"
    if sys.platform == "win32":
        return "cloudflared-windows-amd64.exe"
    return "cloudflared-linux-arm64" if machine in ("aarch64", "arm64") else "cloudflared-linux-amd64"


def binary_name() -> str:
    return "cloudflared.exe" if sys.platform == "win32" else "cloudflared"


def parse_checksums(release_body: str) -> dict:
    """Строки вида «cloudflared-darwin-arm64.tgz: <sha256>» из описания релиза."""
    sums = {}
    for m in re.finditer(r"^\s*(cloudflared[\w.\-]*)\s*:\s*([0-9a-f]{64})\s*$", release_body or "", re.MULTILINE):
        sums[m.group(1)] = m.group(2)
    return sums


def _http_get(url: str, timeout: float = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "MedDictate", "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def find_cloudflared(bin_dir: Path, configured: Optional[str] = None) -> Optional[Path]:
    candidates = []
    if configured:
        candidates.append(Path(configured).expanduser())
    candidates.append(bin_dir / binary_name())
    which = shutil.which("cloudflared")
    if which:
        candidates.append(Path(which))
    # приложения, запущенные из Finder/меню «Пуск», не видят PATH терминала — проверяем стандартные места
    candidates += [Path(p) for p in (
        "/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared",                # Homebrew (macOS)
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",                       # winget / MSI (Windows)
        r"C:\Program Files\cloudflared\cloudflared.exe",
    )]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return c
    return None


def download_cloudflared(bin_dir: Path, progress: Optional[Callable[[str], None]] = None) -> Path:
    """Скачивает cloudflared для этой ОС и проверяет SHA-256. Возвращает путь к программе."""
    say = progress or (lambda _m: None)
    bin_dir.mkdir(parents=True, exist_ok=True)
    say("Получаю сведения о последней версии cloudflared…")
    release = json.loads(_http_get(RELEASE_API, timeout=30))
    name = asset_name()
    asset = next((a for a in release.get("assets", []) if a.get("name") == name), None)
    if asset is None:
        raise RuntimeError(f"В релизе {release.get('tag_name')} нет файла {name}")
    expected = parse_checksums(release.get("body", "")).get(name)
    if not expected:
        raise RuntimeError("В описании релиза нет контрольной суммы — загрузка отменена из соображений безопасности")
    say(f"Скачиваю {name} ({asset.get('size', 0) / 1e6:.0f} МБ)…")
    data = _http_get(asset["browser_download_url"], timeout=300)
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise RuntimeError(f"Контрольная сумма не совпала ({actual[:12]}… ≠ {expected[:12]}…) — файл отброшен")
    target = bin_dir / binary_name()
    if name.endswith(".tgz"):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            member = next(m for m in tar.getmembers() if Path(m.name).name == "cloudflared" and m.isfile())
            target.write_bytes(tar.extractfile(member).read())
    else:
        target.write_bytes(data)
    target.chmod(0o755)
    log.info("cloudflared %s установлен: %s (SHA-256 проверен)", release.get("tag_name"), target)
    say("cloudflared установлен")
    return target


class CloudflaredTunnel:
    """Запускает cloudflared и сообщает публичный адрес.

    * Быстрый туннель (по умолчанию): без учётной записи, адрес *.trycloudflare.com меняется при каждом запуске.
    * Постоянный туннель: `tunnel_token` + `tunnel_hostname` из панели Cloudflare Zero Trust — адрес постоянный.
    """

    def __init__(self, local_url: str, bin_dir: Path, *, configured_binary: Optional[str] = None,
                 tunnel_token: Optional[str] = None, tunnel_hostname: Optional[str] = None,
                 on_url: Optional[Callable[[Optional[str], str], None]] = None):
        self.local_url = local_url
        self.bin_dir = bin_dir
        self.configured_binary = configured_binary
        self.tunnel_token = tunnel_token
        self.tunnel_hostname = tunnel_hostname
        self.on_url = on_url or (lambda url, status: None)
        self.url: Optional[str] = None
        self.status = "выключено"
        self._proc: Optional[subprocess.Popen] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _set(self, url: Optional[str], status: str) -> None:
        self.url, self.status = url, status
        try:
            self.on_url(url, status)
        except Exception:
            log.exception("Ошибка обработчика адреса туннеля")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="cloudflared", daemon=True)
        self._thread.start()

    def _command(self, exe: Path) -> list:
        base = [str(exe), "tunnel", "--no-autoupdate"]
        if self.tunnel_token:
            return base + ["run", "--token", self.tunnel_token]
        return base + ["--url", self.local_url]

    def _run(self) -> None:
        backoff = 3.0
        while not self._stop.is_set():
            try:
                exe = find_cloudflared(self.bin_dir, self.configured_binary)
                if exe is None:
                    self._set(None, "скачивание cloudflared…")
                    try:
                        exe = download_cloudflared(self.bin_dir, lambda m: self._set(None, m))
                    except OSError as exc:                               # сеть, прокси, 403 от GitHub
                        log.warning("Загрузка cloudflared: %s", exc)
                        self._set(None, MANUAL_HINT)
                        return
                self._set(None, "подключение к Cloudflare…")
                extra = {}
                if sys.platform == "win32":
                    extra["creationflags"] = 0x08000000 | 0x00000200   # без окна консоли + своя группа процессов
                else:
                    extra["start_new_session"] = True                   # остановка завершает всю группу
                self._proc = subprocess.Popen(self._command(exe), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                              text=True, encoding="utf-8", errors="replace", **extra)
                if self.tunnel_token and self.tunnel_hostname:
                    self._set(f"https://{self.tunnel_hostname}", "подключено (постоянный адрес)")
                started = time.monotonic()
                for line in self._proc.stdout:                         # журнал cloudflared построчно
                    if self._stop.is_set():
                        break
                    m = _URL_RE.search(line)
                    if m and not self.tunnel_token and self.url != m.group(0):
                        self._set(m.group(0), "подключено")
                        log.info("Туннель через интернет: %s", m.group(0))
                    if "ERR" in line:
                        log.debug("cloudflared: %s", line.strip())
                code = self._proc.wait()
                if self._stop.is_set():
                    break
                log.warning("cloudflared завершился (код %s), перезапуск через %.0f с", code, backoff)
                self._set(None, "соединение потеряно, переподключение…")
                if time.monotonic() - started > 60:
                    backoff = 3.0
            except Exception as exc:  # noqa: BLE001 — нет интернета, GitHub недоступен и т.п.
                log.exception("Туннель не запущен")
                self._set(None, f"ошибка: {exc}")
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, 120.0)
        self._set(None, "выключено")

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                if sys.platform == "win32":
                    proc.terminate()
                else:
                    import signal
                    os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except (subprocess.TimeoutExpired, ProcessLookupError, PermissionError):
                proc.kill()
        self._set(None, "выключено")
