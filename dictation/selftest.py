"""Самопроверка собранного приложения без интерфейса: `MedDictate --self-test --out result.json`.

Проверяет то, что чаще всего ломается при упаковке: ресурсы внутри сборки, нативные
библиотеки (PortAudio, webrtcvad, CTranslate2/MLX, Qt, pyobjc), текстовый конвейер,
генерацию сертификата и QR-кода, а также реальный запуск HTTPS-сервера смартфона.
Модель не загружается: тест быстрый и работает без интернета.
"""
from __future__ import annotations

import importlib
import json
import os
import socket
import ssl
import sys
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path


def _check(results: dict, name: str, fn) -> None:
    try:
        detail = fn()
        results[name] = {"ok": True, "detail": detail if detail is not None else ""}
    except Exception as exc:  # noqa: BLE001
        results[name] = {"ok": False, "detail": f"{type(exc).__name__}: {exc}",
                         "trace": traceback.format_exc(limit=3)}


def _import(*mods: str):
    def run():
        versions = []
        for m in mods:
            mod = importlib.import_module(m)
            versions.append(f"{m} {getattr(mod, '__version__', '')}".strip())
        return ", ".join(versions)
    return run


def run_self_test(out_path=None) -> int:
    from . import __version__, paths
    from .config import is_apple_silicon

    results: dict = {}
    tmp = Path(tempfile.mkdtemp(prefix="meddictate-selftest-"))
    os.environ["MEDDICTATE_HOME"] = str(tmp)          # не трогаем данные пользователя

    def resources():
        need = ["config.json", "data/medical_vocabulary.json", "data/macros.json",
                "dictation/mobile/mobile_client.html", "assets/icon.png"]
        missing = [p for p in need if not paths.resource(*p.split("/")).exists()]
        if missing:
            raise FileNotFoundError(", ".join(missing))
        return str(paths.resource_dir())
    _check(results, "resources", resources)

    def config():
        from .config import AppConfig
        cfg = AppConfig.load(paths.ensure_user_files())
        return f"профилей {len(cfg.profiles)}, движок {cfg.stt.resolved_backend()}, хоткеи {cfg.hotkeys.push_to_talk}"
    _check(results, "config", config)

    def text_pipeline():
        from .commands import CommandParser, load_macros
        from .formatter import Formatter
        from .postprocessor import PostProcessor
        from .vocabulary import load_vocabularies
        vocab = load_vocabularies([paths.resource("data", "medical_vocabulary.json")])
        parser = CommandParser(load_macros([paths.resource("data", "macros.json")]))
        ops = Formatter(PostProcessor(vocab)).render(
            parser.parse("ад 130 на 85 миллиметров ртутного столба точка"))
        text = "".join(o.value for o in ops)
        if text != "АД 130/85 мм рт. ст.":
            raise AssertionError(text)
        return text
    _check(results, "text_pipeline", text_pipeline)

    _check(results, "audio_libs", _import("numpy", "sounddevice", "webrtcvad"))

    def instant_engine():
        import vosk
        from .numbers import normalize_numbers
        vosk.SetLogLevel(-1)
        lib = getattr(vosk, "_c", None)                  # нативная libvosk загрузилась
        if lib is None:
            raise RuntimeError("libvosk не загружена")
        out = normalize_numbers("ад сто двадцать на восемьдесят")
        if out != "ад 120 на 80":
            raise AssertionError(out)
        return "vosk ок, числа ок"
    _check(results, "instant_engine", instant_engine)
    _check(results, "qt", _import("PyQt6.QtCore", "PyQt6.QtGui", "PyQt6.QtWidgets"))
    _check(results, "mobile_libs", _import("fastapi", "uvicorn", "websockets", "cryptography", "qrcode", "PIL"))
    _check(results, "model_download", _import("huggingface_hub"))
    if is_apple_silicon():
        _check(results, "stt_engine", _import("mlx.core", "mlx_whisper"))
    else:
        _check(results, "stt_engine", _import("ctranslate2", "faster_whisper"))
    if sys.platform == "darwin":
        _check(results, "macos_libs", _import("Quartz", "AppKit", "ApplicationServices", "AVFoundation",
                                              "pynput.keyboard"))
    elif sys.platform == "win32":
        _check(results, "windows_libs", _import("keyboard", "pyperclip"))
    _check(results, "platform", lambda: type(__import__("dictation.platforms", fromlist=["x"]).get_platform()).__name__)

    def portaudio():
        import sounddevice as sd
        return f"PortAudio {sd.get_portaudio_version()[1]}, устройств {len(sd.query_devices())}"
    _check(results, "portaudio", portaudio)

    def mobile_server():
        from .config import MobileConfig
        from .mobile.mobile_mic_server import MobileMicServer, make_qr_image

        class _Ctrl:
            def snapshot(self): return {"status": "ready"}
            def quick_commands(self): return []
            def list_macros(self): return []

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        server = MobileMicServer(MobileConfig(port=port, bind="127.0.0.1", host_ip="127.0.0.1"), _Ctrl(), tmp)
        make_qr_image(server.pairing_url)
        server.start()
        try:
            ctx = ssl.create_default_context()
            ctx.load_verify_locations(cafile=str(server.cert_path))   # сертификат проверяется по-настоящему
            ctx.check_hostname = False                                 # IP 127.0.0.1 есть в SAN, но проверку имени
            last = None                                               # упрощаем для локального теста
            for _ in range(50):
                try:
                    with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/health", context=ctx, timeout=2) as r:
                        body = json.loads(r.read())
                    if body.get("ok"):
                        return f"HTTPS OK на порту {port}"
                except Exception as exc:  # noqa: BLE001 — сервер ещё стартует
                    last = exc
                    time.sleep(0.1)
            raise RuntimeError(f"сервер не ответил: {last}")
        finally:
            server.stop()
    _check(results, "mobile_server", mobile_server)

    ok = all(r["ok"] for r in results.values())
    report = {"app": "MedDictate", "version": __version__, "platform": sys.platform,
              "frozen": paths.IS_FROZEN, "ok": ok, "checks": results}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if out_path:
        Path(out_path).write_text(text, encoding="utf-8")
    try:
        print(text)
    except Exception:  # noqa: BLE001 — оконная сборка без консоли
        pass
    return 0 if ok else 1
