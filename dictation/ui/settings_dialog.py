"""Окно «Настройки»: все параметры без ручной правки JSON.

Изменения записываются в config.json пользователя (комментарии и прочие ключи сохраняются)
и вступают в силу после перезапуска, который предлагается сразу.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                             QKeySequenceEdit, QLabel, QMessageBox, QPushButton, QSpinBox, QTabWidget,
                             QVBoxLayout, QWidget)

from .. import APP_NAME, autostart, model_manager
from ..config import AppConfig, current_os
from ..paths import logs_dir, open_in_file_manager, user_dir

IS_MAC = sys.platform == "darwin"
LANGUAGES = [("ru", "Русский"), ("uz", "Oʻzbekcha"), ("en", "English"), ("kk", "Қазақша")]
_KEY_ALIASES = {"esc": "escape", "del": "delete", "ins": "insert", "pgup": "page up", "pgdown": "page down"}


def combo_from_sequence(seq: QKeySequence):
    """QKeySequence → строка формата конфига ('alt+space', 'ctrl+shift+d', 'f9')."""
    if seq.isEmpty():
        return None
    kc = seq[0]
    mods, key = kc.keyboardModifiers(), kc.key()
    km = Qt.KeyboardModifier
    parts = []
    if IS_MAC:                                  # в Qt на macOS Control = ⌘, Meta = Control
        if mods & km.ControlModifier:
            parts.append("cmd")
        if mods & km.MetaModifier:
            parts.append("ctrl")
    else:
        if mods & km.ControlModifier:
            parts.append("ctrl")
        if mods & km.MetaModifier:
            parts.append("windows")
    if mods & km.AltModifier:
        parts.append("alt")
    if mods & km.ShiftModifier:
        parts.append("shift")
    name = QKeySequence(key).toString(QKeySequence.SequenceFormat.PortableText).lower()
    if not name:
        return None
    parts.append(_KEY_ALIASES.get(name, name))
    return "+".join(parts)


def validate_combo(combo: str) -> str:
    """Возвращает текст ошибки или ''."""
    if IS_MAC:
        from ..platforms.macos import parse_combo
        try:
            parse_combo(combo)
        except ValueError as exc:
            return str(exc)
    return ""


class HotkeyEdit(QKeySequenceEdit):
    def __init__(self, combo: str, parent=None):
        super().__init__(parent)
        if hasattr(self, "setMaximumSequenceLength"):
            self.setMaximumSequenceLength(1)
        self.combo = combo
        self.setToolTip("Нажмите новое сочетание клавиш")
        self._show(combo)
        self.editingFinished.connect(self._done)

    def _show(self, combo: str) -> None:
        self.blockSignals(True)
        self.setKeySequence(QKeySequence(combo.replace("cmd", "ctrl") if IS_MAC else combo))
        self.blockSignals(False)

    def _done(self) -> None:
        combo = combo_from_sequence(self.keySequence())
        err = validate_combo(combo) if combo else "пустое сочетание"
        if err:
            QMessageBox.warning(self, APP_NAME, f"Сочетание не поддерживается: {err}")
            self._show(self.combo)
            return
        self.combo = combo
        self._show(combo)


class SettingsDialog(QDialog):
    def __init__(self, config_path: Path, *, on_model=None, on_restart=None, parent=None):
        super().__init__(parent)
        self.config_path = config_path
        self.cfg = AppConfig.load(config_path)
        self.raw = json.loads(config_path.read_text(encoding="utf-8"))
        self.on_restart = on_restart
        self.os_key = current_os()
        self.setWindowTitle(f"{APP_NAME} — настройки")
        self.setMinimumWidth(680)

        tabs = QTabWidget()
        tabs.addTab(self._general_tab(), "Общие")
        tabs.addTab(self._speech_tab(on_model), "Распознавание")
        tabs.addTab(self._audio_tab(), "Микрофон")
        tabs.addTab(self._hotkeys_tab(), "Клавиши")
        tabs.addTab(self._insert_tab(), "Вставка")
        tabs.addTab(self._mobile_tab(), "Смартфон")
        tabs.addTab(self._privacy_tab(), "Приватность")

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        box.accepted.connect(self._save)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(box)

    # --- вкладки -------------------------------------------------------------------------
    def _form(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return w, f

    def _general_tab(self):
        w, f = self._form()
        self.profile = QComboBox()
        self.profile.addItems(list(self.cfg.profiles))
        self.profile.setCurrentText(self.cfg.active_profile)
        f.addRow("Профиль по умолчанию:", self.profile)
        self.autostart = QCheckBox("Запускать при входе в систему")
        self.autostart.setChecked(autostart.is_enabled())
        self.autostart.setEnabled(autostart.is_supported())
        f.addRow(self.autostart)
        self.show_hud = QCheckBox("Показывать плавающую панель (HUD)")
        self.show_hud.setChecked(self.cfg.ui.show_hud)
        f.addRow(self.show_hud)
        if IS_MAC:
            self.hide_dock = QCheckBox("Не показывать значок в Dock (только строка меню)")
            self.hide_dock.setChecked(self.cfg.ui.hide_dock_icon)
            f.addRow(self.hide_dock)
        row = QHBoxLayout()
        for title, path in (("Папка словарей и макросов", user_dir() / "data"), ("Папка логов", logs_dir())):
            b = QPushButton(title)
            b.clicked.connect(lambda _c=False, p=path: open_in_file_manager(p))
            row.addWidget(b)
        f.addRow(row)
        hint = QLabel("Словари (medical_vocabulary.json) и шаблоны (macros.json) редактируются в папке данных; "
                      "изменения применяются при смене профиля или перезапуске.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        f.addRow(hint)
        return w

    def _speech_tab(self, on_model):
        w, f = self._form()
        backend = self.cfg.stt.resolved_backend()
        f.addRow("Движок:", QLabel("Apple MLX (Metal)" if backend == "mlx" else "faster-whisper"))
        ref = Path(model_manager.configured_model_ref(self.cfg)).name
        row = QHBoxLayout()
        row.addWidget(QLabel(ref))
        if on_model:
            b = QPushButton("Сменить / скачать…")
            b.clicked.connect(lambda: (self.reject(), on_model()))
            row.addWidget(b)
        f.addRow("Модель:", row)
        self.language = QComboBox()
        for code, title in LANGUAGES:
            self.language.addItem(title, code)
        idx = self.language.findData(self.raw.get("language", "ru"))
        self.language.setCurrentIndex(max(idx, 0))
        f.addRow("Язык диктовки:", self.language)
        self.auto_punct = QCheckBox("Автоматическая пунктуация (иначе знаки — только голосом: «точка», «запятая»)")
        self.auto_punct.setChecked(not self.cfg.text.strip_auto_punctuation)
        f.addRow(self.auto_punct)
        self.auto_cap = QCheckBox("Заглавная буква в начале предложения")
        self.auto_cap.setChecked(self.cfg.text.auto_capitalize)
        f.addRow(self.auto_cap)
        self.fillers = QCheckBox("Убирать слова-паразиты и звуки-паузы («угу», «ага», «эээ», «ммм»)")
        self.fillers.setChecked(self.cfg.text.remove_fillers)
        f.addRow(self.fillers)
        self.live = QCheckBox("Показывать текст, пока вы говорите (предпросмотр на панели и телефоне)")
        self.live.setChecked(self.cfg.ui.live_preview)
        f.addRow(self.live)
        self.live_insert = QCheckBox("Живой ввод: печатать текст в поле прямо во время речи "
                                     "(в конце фразы исправляется автоматически)")
        self.live_insert.setChecked(self.cfg.ui.live_insert)
        f.addRow(self.live_insert)
        if backend == "faster-whisper":
            self.device = QComboBox()
            for code, title in (("auto", "Автоматически"), ("cuda", "Видеокарта NVIDIA (CUDA)"), ("cpu", "Процессор")):
                self.device.addItem(title, code)
            self.device.setCurrentIndex(max(self.device.findData(self.cfg.stt.device), 0))
            f.addRow("Устройство:", self.device)
        return w

    def _audio_tab(self):
        w, f = self._form()
        self.source = QComboBox()
        self.source.addItem("Микрофон компьютера", "local")
        self.source.addItem("Смартфон (Wi-Fi)", "mobile")
        self.source.setCurrentIndex(max(self.source.findData(self.cfg.audio.source), 0))
        f.addRow("Источник по умолчанию:", self.source)
        self.mic = QComboBox()
        self.mic.addItem("Системный по умолчанию", None)
        try:
            import sounddevice as sd
            seen = set()
            for d in sd.query_devices():
                if d.get("max_input_channels", 0) > 0 and d["name"] not in seen:
                    seen.add(d["name"])
                    self.mic.addItem(d["name"], d["name"])
        except Exception as exc:  # noqa: BLE001
            self.mic.addItem(f"(список недоступен: {exc})", None)
        cur = self.cfg.audio.input_device
        if cur is not None and self.mic.findData(cur) < 0:
            self.mic.addItem(str(cur), cur)
        self.mic.setCurrentIndex(max(self.mic.findData(cur), 0))
        f.addRow("Микрофон:", self.mic)
        self.vad = QComboBox()
        for lvl, title in ((0, "0 — тихий кабинет"), (1, "1"), (2, "2 — обычно"), (3, "3 — шумное помещение")):
            self.vad.addItem(title, lvl)
        self.vad.setCurrentIndex(max(self.vad.findData(self.cfg.audio.vad_aggressiveness), 0))
        f.addRow("Фильтр шума (VAD):", self.vad)
        self.silence = QSpinBox()
        self.silence.setRange(300, 3000)
        self.silence.setToolTip("Меньше — текст появляется быстрее, но длинные паузы в речи делят фразу")
        self.silence.setSingleStep(100)
        self.silence.setSuffix(" мс")
        self.silence.setValue(self.cfg.audio.silence_ms_to_end)
        f.addRow("Пауза конца фразы:", self.silence)
        return w

    def _hotkeys_tab(self):
        w, f = self._form()
        hk = self.cfg.hotkeys
        self.hk_ptt, self.hk_toggle, self.hk_pause = (HotkeyEdit(hk.push_to_talk), HotkeyEdit(hk.toggle),
                                                      HotkeyEdit(hk.pause))
        f.addRow("Удерживать для записи (PTT):", self.hk_ptt)
        f.addRow("Запись вкл/выкл:", self.hk_toggle)
        f.addRow("Пауза:", self.hk_pause)
        self.suppress = QCheckBox("Не передавать эти клавиши в активное окно")
        self.suppress.setChecked(hk.suppress)
        f.addRow(self.suppress)
        hint = QLabel("Щёлкните по полю и нажмите сочетание. "
                      + ("На macOS нужны права «Мониторинг ввода»." if IS_MAC else ""))
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)
        f.addRow(hint)
        return w

    def _insert_tab(self):
        w, f = self._form()
        ins = self.cfg.insertion
        self.method = QComboBox()
        self.method.addItem("Через буфер обмена (быстро, рекомендуется)", "clipboard")
        self.method.addItem("Набор символов (если программа блокирует вставку)", "type")
        self.method.setCurrentIndex(max(self.method.findData(ins.method), 0))
        f.addRow("Способ вставки:", self.method)
        self.newline = QComboBox()
        for code, title in ((None, "Текстом (Word, Pages, большинство МИС)"), ("enter", "Клавишей Enter"),
                            ("shift+enter", "Shift+Enter (веб-формы, чаты)")):
            self.newline.addItem(title, code)
        self.newline.setCurrentIndex(max(self.newline.findData(ins.newline_key), 0))
        f.addRow("Перенос строки:", self.newline)
        self.restore = QCheckBox("Восстанавливать содержимое буфера обмена")
        self.restore.setChecked(ins.restore_clipboard)
        f.addRow(self.restore)
        self.guard = QCheckBox("Не вставлять, если за время распознавания сменилось окно")
        self.guard.setChecked(ins.guard_window_change)
        f.addRow(self.guard)
        return w

    def _mobile_tab(self):
        w, f = self._form()
        m = self.cfg.mobile
        self.m_enabled = QCheckBox("Разрешить подключение смартфона по Wi-Fi")
        self.m_enabled.setChecked(m.enabled)
        f.addRow(self.m_enabled)
        self.m_port = QSpinBox()
        self.m_port.setRange(1024, 65535)
        self.m_port.setValue(m.port)
        f.addRow("Порт HTTPS:", self.m_port)
        self.m_remote = QCheckBox("Подключение через интернет при запуске (телефон в другой сети)")
        self.m_remote.setChecked(m.remote_access)
        self.m_remote.setToolTip("Cloudflare Tunnel со сквозным шифрованием: звук и текст зашифрованы "
                                 "ключом из QR-кода. Включается и в окне «Подключить смартфон».")
        f.addRow(self.m_remote)
        self.m_switch = QCheckBox("Запись с телефона переключает источник на «Смартфон»")
        self.m_switch.setChecked(m.auto_switch_source)
        f.addRow(self.m_switch)
        self.m_ttl = QSpinBox()
        self.m_ttl.setRange(1, 168)
        self.m_ttl.setSuffix(" ч")
        self.m_ttl.setValue(int(m.session_ttl_hours))
        f.addRow("Срок сессии телефона:", self.m_ttl)
        return w

    def _privacy_tab(self):
        w, f = self._form()
        self.preview = QCheckBox("Показывать последний распознанный текст в панели")
        self.preview.setChecked(self.cfg.privacy.show_preview)
        f.addRow(self.preview)
        self.log_text = QCheckBox("Записывать текст диктовки в лог (только для отладки!)")
        self.log_text.setChecked(self.cfg.privacy.log_transcripts)
        f.addRow(self.log_text)
        note = QLabel("Распознавание выполняется только на этом компьютере. Аудио не сохраняется. "
                      "Сеть используется только для однократной загрузки модели и для связи "
                      "со смартфоном внутри локальной сети.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        f.addRow(note)
        return w

    # --- сохранение ----------------------------------------------------------------------
    def _save(self) -> None:
        r = self.raw
        r["active_profile"] = self.profile.currentText()
        r["language"] = self.language.currentData()
        r.setdefault("ui", {})["show_hud"] = self.show_hud.isChecked()
        if IS_MAC:
            r["ui"]["hide_dock_icon"] = self.hide_dock.isChecked()
        t = r.setdefault("text", {})
        t["strip_auto_punctuation"] = not self.auto_punct.isChecked()
        t["auto_capitalize"] = self.auto_cap.isChecked()
        t["remove_fillers"] = self.fillers.isChecked()
        r["ui"]["live_preview"] = self.live.isChecked()
        r["ui"]["live_insert"] = self.live_insert.isChecked()
        if hasattr(self, "device"):
            r.setdefault("stt", {})["device"] = self.device.currentData()
        a = r.setdefault("audio", {})
        a["source"] = self.source.currentData()
        a["input_device"] = self.mic.currentData()
        a["vad_aggressiveness"] = self.vad.currentData()
        a["silence_ms_to_end"] = self.silence.value()
        hk = r.setdefault("hotkeys", {})
        hk["suppress"] = self.suppress.isChecked()
        hk.setdefault(self.os_key, {}).update({"push_to_talk": self.hk_ptt.combo, "toggle": self.hk_toggle.combo,
                                              "pause": self.hk_pause.combo})
        ins = r.setdefault("insertion", {})
        ins["method"] = self.method.currentData()
        ins["newline_key"] = self.newline.currentData()
        ins["restore_clipboard"] = self.restore.isChecked()
        ins["guard_window_change"] = self.guard.isChecked()
        mob = r.setdefault("mobile", {})
        mob["enabled"] = self.m_enabled.isChecked()
        mob["port"] = self.m_port.value()
        mob["auto_switch_source"] = self.m_switch.isChecked()
        mob["remote_access"] = self.m_remote.isChecked()
        mob["session_ttl_hours"] = self.m_ttl.value()
        p = r.setdefault("privacy", {})
        p["show_preview"] = self.preview.isChecked()
        p["log_transcripts"] = self.log_text.isChecked()

        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        AppConfig.load(tmp)                          # не сохраняем то, что не загрузится
        tmp.replace(self.config_path)
        if autostart.is_supported() and self.autostart.isChecked() != autostart.is_enabled():
            autostart.set_enabled(self.autostart.isChecked())
        self.accept()
        if self.on_restart and QMessageBox.question(
                None, APP_NAME, "Настройки сохранены. Перезапустить приложение, чтобы применить их?",
        ) == QMessageBox.StandardButton.Yes:
            self.on_restart()
