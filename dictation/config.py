"""Загрузка конфигурации приложения из config.json.

Ключи, начинающиеся с "_", считаются комментариями и игнорируются.
Неизвестные ключи не роняют приложение — только пишут предупреждение в лог.
"""
from __future__ import annotations

import json
import logging
import platform
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Optional, Union

log = logging.getLogger(__name__)


def current_os() -> str:
    if sys.platform == "darwin":
        return "macos"
    return "windows" if sys.platform == "win32" else "linux"


def is_apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"

# Известные «галлюцинации» Whisper на тишине/шуме (особенно в русском языке).
DEFAULT_HALLUCINATIONS = [
    r"продолжение следует",
    r"субтитр",
    r"спасибо за (?:просмотр|внимание)",
    r"подписывайтесь на канал",
    r"dimatorzok",
    r"редактор субтитров",
]


@dataclass
class STTConfig:
    mode: str = "auto"                 # instant — Vosk, слова во время речи | hybrid — Vosk + исправление Whisper |
                                       # accurate — только Whisper (после паузы) | auto — выбрать при первом запуске
    vosk_model: str = ""               # папка модели Vosk ("" — models/vosk/<модель для языка>)
    vosk_large: bool = False           # большая модель Vosk для русского (1.8 ГБ, точнее, нужно ~16 ГБ памяти)
    backend: str = "auto"              # auto | mlx (Apple Silicon) | faster-whisper (Windows/Linux/Intel Mac)
    mlx_model: str = "mlx-community/whisper-large-v3-turbo"   # репозиторий HF или путь к папке модели MLX
    model: str = "large-v3"            # faster-whisper: tiny…large-v3/large-v3-turbo или путь к папке модели
    device: str = "auto"               # auto | cuda | cpu
    compute_type: str = "auto"         # auto | float16 | int8_float16 | int8 | float32
    model_dir: str = "models"          # куда скачивать/откуда брать модели
    offline_mode: bool = False         # True — никаких обращений к сети, модель только локально
    beam_size: int = 5                 # видеокарта: точнее
    beam_size_cpu: int = 1             # процессор: жадный поиск — в 3–5 раз быстрее при почти той же точности
    cpu_threads: int = 0               # 0 — все физические ядра (но не больше 8)
    use_hotwords: bool = False         # доп. подсказка терминов (если версия faster-whisper поддерживает)
    max_prompt_tokens: int = 200       # лимит initial_prompt (у Whisper окно ~224 токена)
    no_speech_threshold: float = 0.6
    log_prob_threshold: float = -1.0
    hallucination_patterns: list = field(default_factory=lambda: list(DEFAULT_HALLUCINATIONS))

    def resolved_backend(self) -> str:
        if self.backend != "auto":
            return self.backend
        return "mlx" if is_apple_silicon() else "faster-whisper"


@dataclass
class AudioConfig:
    source: str = "local"              # local — микрофон ПК | mobile — смартфон по Wi-Fi
    sample_rate: int = 16000
    frame_ms: int = 30                 # webrtcvad поддерживает 10/20/30 мс
    input_device: Optional[Union[int, str]] = None
    vad_backend: str = "webrtc"        # webrtc | energy
    vad_aggressiveness: int = 2        # 0..3
    energy_threshold: float = 0.012    # для backend=energy или если webrtcvad не установлен
    preroll_ms: int = 300              # сколько звука до начала речи сохранять
    silence_ms_to_end: int = 550       # пауза, завершающая фразу (меньше — быстрее появляется текст)
    min_speech_ms: int = 250           # короче — считаем шумом
    max_segment_s: float = 12.0        # принудительная нарезка длинной речи без пауз
    ptt_tail_ms: int = 150             # дозапись после отпускания Push-to-Talk
    keep_stream_open: bool = True      # True — без задержки старта; кадры вне записи сразу отбрасываются


@dataclass
class HotkeyConfig:
    push_to_talk: str = "f9"
    toggle: str = "f10"
    pause: str = "f11"
    suppress: bool = True              # не передавать эти клавиши в активное окно


DEFAULT_HOTKEYS = {
    "windows": {"push_to_talk": "f9", "toggle": "f10", "pause": "f11"},
    "linux": {"push_to_talk": "f9", "toggle": "f10", "pause": "f11"},
    # Option+Space — удержание; Option+Shift+Space — вкл/выкл; Option+Shift+P — пауза
    "macos": {"push_to_talk": "alt+space", "toggle": "alt+shift+space", "pause": "alt+shift+p"},
}


def _hotkeys_for_os(raw: dict, os_name: str) -> "HotkeyConfig":
    data = dict(DEFAULT_HOTKEYS.get(os_name, {}))
    raw = raw or {}
    data.update({k: v for k, v in raw.items() if not isinstance(v, dict)})   # общие ключи
    if isinstance(raw.get(os_name), dict):
        data.update(raw[os_name])                                              # ключи конкретной ОС
    for other in DEFAULT_HOTKEYS:
        data.pop(other, None)
    return _build(HotkeyConfig, data, f"hotkeys.{os_name}")


@dataclass
class InsertionConfig:
    method: str = "clipboard"          # clipboard | type
    restore_clipboard: bool = True
    exclude_from_clipboard_history: bool = True  # Windows: не попадать в Win+V и облачный буфер
    paste_delay_ms: int = 40
    restore_delay_ms: int = 350
    typing_delay_ms: int = 5
    newline_key: Optional[str] = None  # None — "\n" вставляется текстом; "enter" / "shift+enter" — клавишей
    guard_window_change: bool = True   # не вставлять, если активное окно сменилось за время распознавания


@dataclass
class TextConfig:
    strip_auto_punctuation: bool = True   # убрать пунктуацию Whisper, ставить только по голосовым командам
    auto_capitalize: bool = True
    literal_prefix: str = "буквально"     # «буквально точка» → слово «точка», а не знак
    macro_prefixes: list = field(default_factory=lambda: ["вставить", "вставь"])
    macro_fuzzy_threshold: float = 0.86
    remove_fillers: bool = True        # убирать «угу», «ага», «эээ», «ммм» и т.п.
    extra_fillers: list = field(default_factory=list)   # свои слова-паразиты: ["типа", "короче"]


@dataclass
class LLMConfig:
    enabled: bool = False
    endpoint: str = "http://127.0.0.1:11434/api/generate"   # Ollama; разрешён только localhost
    model: str = "qwen2.5:7b-instruct"
    timeout_s: float = 10.0
    max_length_change: float = 0.3     # отклоняем ответ, если длина изменилась сильнее


@dataclass
class PrivacyConfig:
    log_transcripts: bool = False      # не писать текст диктовки в лог (персональные данные)
    show_preview: bool = True          # показывать последнюю фразу в виджете


@dataclass
class MobileConfig:
    enabled: bool = True
    port: int = 8443
    bind: str = "0.0.0.0"
    host_ip: Optional[str] = None      # None — определить локальный IP автоматически
    cert_dir: str = "certs"
    cert_file: Optional[str] = None    # свой сертификат (например, от mkcert) вместо самоподписанного
    key_file: Optional[str] = None
    allow_public_ips: bool = False     # принимать подключения только из частных сетей (LAN)
    max_pin_attempts: int = 5
    session_ttl_hours: float = 12.0
    auto_switch_source: bool = True    # нажатие записи на телефоне переключает источник на «Смартфон»
    remote_access: bool = False        # включать при запуске подключение через интернет (Cloudflare Tunnel)
    cloudflared_path: Optional[str] = None   # свой путь к cloudflared (иначе скачивается автоматически)
    tunnel_token: Optional[str] = None       # постоянный туннель Cloudflare (необязательно)
    tunnel_hostname: Optional[str] = None    # его адрес, например dictation.myclinic.uz


@dataclass
class UIConfig:
    show_hud: bool = True
    live_preview: bool = True          # показывать текст, пока врач ещё говорит
    live_insert: bool = True           # и сразу печатать устоявшиеся слова в поле (живой ввод)
    hide_dock_icon: bool = True        # macOS: приложение только в строке меню


@dataclass
class ProfileConfig:
    vocabularies: list = field(default_factory=list)
    macros: list = field(default_factory=list)
    prompt_header: str = ""


CONFIG_VERSION = 2


def migrate_config_file(path) -> bool:
    """Обновляет config.json пользователя после обновления программы.
    Меняются только значения, которые пользователь не трогал (равны старым значениям по умолчанию)."""
    from pathlib import Path as _P
    path = _P(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    version = int(raw.get("config_version", 1))
    if version >= CONFIG_VERSION:
        return False
    audio = raw.setdefault("audio", {})
    if audio.get("silence_ms_to_end", 700) == 700:
        audio["silence_ms_to_end"] = 550
    if float(audio.get("max_segment_s", 25.0)) == 25.0:
        audio["max_segment_s"] = 12.0
    raw.setdefault("text", {}).setdefault("remove_fillers", True)
    raw.setdefault("ui", {}).setdefault("live_preview", True)
    raw["ui"].setdefault("live_insert", True)
    raw["config_version"] = CONFIG_VERSION
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("config.json обновлён до версии %d", CONFIG_VERSION)
    return True


def _build(cls, data: Optional[dict], section: str):
    data = data or {}
    names = {f.name for f in fields(cls)}
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        if key.startswith("_"):
            continue
        if key not in names:
            log.warning("Неизвестный параметр конфигурации %s.%s — пропущен", section, key)
            continue
        kwargs[key] = value
    return cls(**kwargs)


@dataclass
class AppConfig:
    language: str = "ru"
    stt: STTConfig = field(default_factory=STTConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    hotkeys: HotkeyConfig = field(default_factory=HotkeyConfig)
    insertion: InsertionConfig = field(default_factory=InsertionConfig)
    text: TextConfig = field(default_factory=TextConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    mobile: MobileConfig = field(default_factory=MobileConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    profiles: dict = field(default_factory=dict)
    active_profile: str = ""
    base_dir: Path = field(default_factory=Path.cwd)

    @classmethod
    def load(cls, path: Union[str, Path]) -> "AppConfig":
        path = Path(path).resolve()
        with path.open(encoding="utf-8") as fh:
            raw = json.load(fh)

        profiles = {
            name: _build(ProfileConfig, prof, f"profiles.{name}")
            for name, prof in (raw.get("profiles") or {}).items()
            if not name.startswith("_")
        }
        if not profiles:
            raise ValueError("В config.json не задан ни один профиль (раздел \"profiles\").")

        active = raw.get("active_profile") or next(iter(profiles))
        if active not in profiles:
            log.warning("Профиль %r не найден, используется %r", active, next(iter(profiles)))
            active = next(iter(profiles))

        return cls(
            language=raw.get("language", "ru"),
            stt=_build(STTConfig, raw.get("stt"), "stt"),
            audio=_build(AudioConfig, raw.get("audio"), "audio"),
            hotkeys=_hotkeys_for_os(raw.get("hotkeys"), current_os()),
            insertion=_build(InsertionConfig, raw.get("insertion"), "insertion"),
            text=_build(TextConfig, raw.get("text"), "text"),
            llm=_build(LLMConfig, raw.get("llm_corrector"), "llm_corrector"),
            privacy=_build(PrivacyConfig, raw.get("privacy"), "privacy"),
            mobile=_build(MobileConfig, raw.get("mobile"), "mobile"),
            ui=_build(UIConfig, raw.get("ui"), "ui"),
            profiles=profiles,
            active_profile=active,
            base_dir=path.parent,
        )

    def resolve(self, p: Union[str, Path]) -> Path:
        q = Path(p)
        return q if q.is_absolute() else (self.base_dir / q)
