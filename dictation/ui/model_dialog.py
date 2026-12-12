"""Диагностика компьютера, выбор и загрузка модели распознавания
(мастер первого запуска и пункт меню «Диагностика и модель…»)."""
from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                             QRadioButton, QVBoxLayout)

from .. import APP_NAME, diagnostics, model_manager, stt_vosk
from ..config import AppConfig


MODES = [
    ("instant", "⚡ Мгновенно",
     "Слова появляются в поле прямо во время речи. Работает на любом компьютере, даже слабом "
     "(движок Vosk, {vosk} МБ). Точность ниже, чем у Whisper: проверяйте редкие термины."),
    ("hybrid", "⚡✓ Мгновенно + исправление",
     "Слова появляются сразу, а через 1–2 с после паузы Whisper уточняет фразу. "
     "Нужен быстрый компьютер (видеокарта NVIDIA, Mac M1+ или мощный процессор)."),
    ("accurate", "✓ Только точно",
     "Только Whisper: самый точный текст, но он появляется после паузы. На слабом компьютере — с задержкой."),
]


class _Signals(QObject):
    finished = pyqtSignal(str)       # "" — успех, иначе текст ошибки
    diagnosed = pyqtSignal(object, object)   # (SystemInfo, Recommendation)
    vosk_progress = pyqtSignal(int, int)


class ModelDialog(QDialog):
    def __init__(self, cfg: AppConfig, config_path: Path, *, first_run: bool = False, parent=None):
        super().__init__(parent)
        self.cfg, self.config_path = cfg, config_path
        self.backend = cfg.stt.resolved_backend()
        self.models = model_manager.CATALOG[self.backend]
        self._downloading = None
        self._signals = _Signals()
        self._signals.finished.connect(self._on_finished)
        self._signals.diagnosed.connect(self._on_diagnosed)
        self._signals.vosk_progress.connect(self._on_vosk_progress)
        self._plan: list = []
        self.first_run = first_run
        self.setWindowTitle(f"{APP_NAME} — диагностика и модель распознавания")
        self.setMinimumWidth(560)

        lay = QVBoxLayout(self)
        if first_run:
            title = QLabel(f"Добро пожаловать в {APP_NAME}")
            f = QFont()
            f.setPointSize(17)
            f.setBold(True)
            title.setFont(f)
            lay.addWidget(title)
            intro = QLabel(
                "Распознавание речи работает <b>полностью на этом компьютере</b>: голос и тексты пациентов "
                "никуда не отправляются. Для этого один раз нужно скачать модель распознавания. "
                "После загрузки приложение работает без интернета.")
            intro.setWordWrap(True)
            lay.addWidget(intro)
        # --- панель диагностики (заполняется в фоне за 1–2 с) ---------------------------
        self.diag = QFrame()
        self.diag.setStyleSheet("QFrame { background: rgba(61,123,255,0.08); border: 1px solid rgba(61,123,255,0.35);"
                                " border-radius: 10px; } QLabel { background: transparent; border: none; }")
        dl = QVBoxLayout(self.diag)
        self.diag_title = QLabel("🔍 <b>Проверяю компьютер…</b> (процессор, память, видеокарта, скорость)")
        self.diag_body = QLabel("")
        self.diag_body.setWordWrap(True)
        self.diag_reco = QLabel("")
        self.diag_reco.setWordWrap(True)
        self.diag_warn = QLabel("")
        self.diag_warn.setWordWrap(True)
        self.diag_warn.setStyleSheet("color: #b26a00;")
        for w in (self.diag_title, self.diag_body, self.diag_reco, self.diag_warn):
            dl.addWidget(w)
        lay.addWidget(self.diag)

        # --- режим ввода --------------------------------------------------------------------
        hdr = QLabel("<b>Как вводить текст</b>")
        hdr.setStyleSheet("margin-top: 6px;")
        lay.addWidget(hdr)
        self.mode_group = QButtonGroup(self)
        self.mode_radios = {}
        vosk_mb = stt_vosk.vosk_info(cfg).size_mb
        for i, (key, title, note_text) in enumerate(MODES):
            rb = QRadioButton(title)
            note = QLabel(note_text.format(vosk=vosk_mb))
            note.setWordWrap(True)
            note.setStyleSheet("color: gray; margin-left: 24px;")
            self.mode_group.addButton(rb, i)
            self.mode_radios[key] = rb
            lay.addWidget(rb)
            lay.addWidget(note)
            if key == "instant":
                big = stt_vosk.VOSK_LARGE.get(stt_vosk.lang_of(cfg))
                self.large_cb = QCheckBox(
                    f"Большая модель — ошибок примерно в 2 раза меньше ({big.size_mb / 1000:.1f} ГБ, "
                    "нужно 16 ГБ оперативной памяти)" if big else "")
                self.large_cb.setStyleSheet("margin-left: 24px;")
                self.large_cb.setChecked(bool(cfg.stt.vosk_large))
                self.large_cb.setVisible(big is not None)
                self.large_cb.toggled.connect(lambda *_: self._update_buttons())
                lay.addWidget(self.large_cb)
        if cfg.stt.mode in self.mode_radios:
            self.mode_radios[cfg.stt.mode].setChecked(True)
        self.recommended_mode = None
        self.mode_group.idToggled.connect(lambda *_: self._update_buttons())

        self.whisper_hdr = QLabel("<b>Модель Whisper</b> (для исправления и точного режима)")
        self.whisper_hdr.setStyleSheet("margin-top: 6px;")
        lay.addWidget(self.whisper_hdr)
        self.group = QButtonGroup(self)
        self.installed = {m.repo for m in model_manager.installed_models(cfg)}
        current = model_manager.configured_model_ref(cfg)
        self.radios, self.notes = [], []
        for i, m in enumerate(self.models):
            rb = QRadioButton()
            rb.setToolTip(m.repo)
            note = QLabel(m.note)
            note.setStyleSheet("color: gray; margin-left: 24px;")
            self.group.addButton(rb, i)
            lay.addWidget(rb)
            lay.addWidget(note)
            self.radios.append(rb)
            self.notes.append(note)
            if m.folder in current:
                rb.setChecked(True)
        self.recommended = None
        self._label_radios()
        self.group.idToggled.connect(lambda *_: self._update_buttons())
        self.ok_btn_enabled_after_diag = True
        threading.Thread(target=self._diagnose, daemon=True).start()

        free = shutil.disk_usage(model_manager.models_root(cfg).anchor or "/").free / 1e9
        lay.addWidget(QLabel(f"Свободно на диске: {free:.1f} ГБ"))
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.progress)
        lay.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("Выход" if first_run else "Отмена")
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn = QPushButton()
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self._on_ok)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.ok_btn)
        lay.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._update_buttons()

    # --- диагностика ---------------------------------------------------------------------
    def _diagnose(self) -> None:
        try:
            info = diagnostics.collect(self.cfg)
            reco = diagnostics.recommend(info, self.backend, self.models)
        except Exception as exc:  # noqa: BLE001
            info, reco = None, exc
        self._signals.diagnosed.emit(info, reco)

    def _label_radios(self, info=None) -> None:
        for i, (m, rb) in enumerate(zip(self.models, self.radios)):
            text = f"{m.title} — {m.size_gb:.1f} ГБ"
            if info is not None:
                rtf = diagnostics.estimate_rtf(info, self.backend, m.title)
                if rtf is not None:
                    text += f"  ·  ≈{rtf:.1f} с на 1 с речи"
            if m.repo in self.installed:
                text += "  ✓ скачана"
            if self.recommended == i:
                text = "★ " + text + "  (рекомендуется для этого компьютера)"
            rb.setText(text)
            f = rb.font()
            f.setBold(self.recommended == i)
            rb.setFont(f)

    def _on_diagnosed(self, info, reco) -> None:
        if info is None:
            self.diag_title.setText("Диагностика не удалась — выберите модель вручную")
            self.diag_body.setText(str(reco))
            return
        gpu = (f"{info.gpu_name} ({info.gpu_vram_gb:.0f} ГБ)" + (" — CUDA доступна" if info.cuda_usable else
                                                                 " — без CUDA в этой сборке")) \
            if info.nvidia_present else ("Apple Silicon (Metal)" if info.apple_silicon else "нет (NVIDIA не найдена)")
        self.diag_title.setText("✅ <b>Компьютер проверен</b>")
        self.diag_body.setText(
            f"Процессор: {info.cpu_name}, {info.threads} потоков<br>"
            f"Память: {info.ram_gb:.0f} ГБ · свободно на диске: {info.free_disk_gb:.0f} ГБ<br>"
            f"Видеокарта: {gpu}<br>"
            f"Тест скорости: {info.gflops:.0f} ГФЛОПС")
        self.diag_reco.setText(f"<b>Рекомендация:</b> {reco.summary}<br>"
                               + "<br>".join(reco.details))
        self.diag_warn.setText("<br>".join("⚠ " + w for w in reco.warnings))
        self.recommended = next((i for i, m in enumerate(self.models) if m.repo == reco.repo), None)
        self._label_radios(info)
        if self.recommended is not None and (self.first_run or self.group.checkedButton() is None):
            self.radios[self.recommended].setChecked(True)
        self.recommended_mode = reco.mode
        for key, (_k, title, _n) in zip(self.mode_radios, MODES):
            rb = self.mode_radios[key]
            rb.setText(("★ " + title + "  (рекомендуется)") if key == reco.mode else title)
            f = rb.font()
            f.setBold(key == reco.mode)
            rb.setFont(f)
        if self.first_run or self.cfg.stt.mode not in self.mode_radios:
            self.mode_radios[reco.mode].setChecked(True)
            self.large_cb.setChecked(reco.vosk_large)
        if not reco.vosk_large and info.ram_gb:
            self.large_cb.setText(self.large_cb.text() + f" — на этом компьютере {info.ram_gb:.0f} ГБ, не рекомендуется")
        mode_title = next(t for k, t, _ in MODES if k == reco.mode)
        self.diag_reco.setText(f"<b>Рекомендация:</b> режим «{mode_title}»"
                               + ("" if reco.mode == "instant" else f", модель {reco.summary}")
                               + "<br>" + "<br>".join(reco.details))
        self._update_buttons()
        QTimer.singleShot(0, self._fit)
        QTimer.singleShot(150, self._fit)

    def selected(self) -> model_manager.ModelInfo:
        return self.models[max(self.group.checkedId(), 0)]

    def _fit(self) -> None:
        """Подогнать высоту окна под содержимое (панель диагностики и список моделей меняются)."""
        self.diag_warn.setVisible(bool(self.diag_warn.text()))
        self.layout().activate()
        lay = self.diag.layout()
        if lay.hasHeightForWidth() and self.diag.width() > 100:
            self.diag.setMinimumHeight(lay.heightForWidth(self.diag.width()))
        self.resize(self.width(), self.sizeHint().height())

    def selected_mode(self):
        for key, rb in self.mode_radios.items():
            if rb.isChecked():
                return key
        return None

    def _needs(self) -> list:
        mode = self.selected_mode()
        plan = []
        if mode in ("instant", "hybrid") and not stt_vosk.is_vosk_dir(self._vosk_target()):
            plan.append("vosk")
        if mode in ("hybrid", "accurate") and self.group.checkedButton() is not None:
            m = self.selected()
            if not model_manager.is_model_dir(model_manager.model_path(self.cfg, m)):
                plan.append(m)
        return plan

    def _vosk_large(self) -> bool:
        return (not self.large_cb.isHidden()) and self.large_cb.isChecked() if hasattr(self, "large_cb") else False

    def _vosk_cfg(self):
        import copy
        c = copy.deepcopy(self.cfg)
        c.stt.vosk_large = self._vosk_large()
        return c

    def _vosk_target(self):
        return stt_vosk.vosk_dir(self._vosk_cfg())

    def _update_buttons(self) -> None:
        mode = self.selected_mode()
        if hasattr(self, "large_cb"):
            self.large_cb.setEnabled(mode in ("instant", "hybrid") and self._downloading is None)
        whisper_on = mode in ("hybrid", "accurate")
        for w in (*self.radios, *self.notes, self.whisper_hdr):
            w.setVisible(whisper_on)
            w.setEnabled(self._downloading is None)
        self._fit()
        ready = mode is not None and (not whisper_on or self.group.checkedButton() is not None)
        self.ok_btn.setEnabled(ready and self._downloading is None)
        if not ready:
            self.ok_btn.setText("Скачать и использовать")
            return
        self.ok_btn.setText("Скачать и использовать" if self._needs() else "Использовать")

    def _on_ok(self) -> None:
        self._plan = self._needs()
        for b in (*self.group.buttons(), *self.mode_group.buttons()):
            b.setEnabled(False)
        self._next_step()

    def _next_step(self) -> None:
        if not self._plan:
            self._finish()
            return
        step = self._plan.pop(0)
        self._downloading = step
        self.ok_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, 1000)
        self._speed_samples = []
        if step == "vosk":
            vcfg = self._vosk_cfg()
            info = stt_vosk.vosk_info(vcfg)
            self.status.setText(f"Загрузка мгновенного движка ({info.size_mb} МБ)… нужна только один раз.")
            self.progress.setFormat("подключение…")
            stt_vosk.download_vosk(vcfg, on_progress=self._signals.vosk_progress.emit,
                                   on_done=lambda err: self._signals.finished.emit(err or ""))
            return
        self.status.setText(f"Загрузка {step.repo}… Нужна только один раз; при обрыве загрузка продолжится "
                            "с места остановки.")
        model_manager.download(self.cfg, step, lambda err: self._signals.finished.emit(err or ""))
        self._timer.start(500)

    def _on_vosk_progress(self, done: int, total: int) -> None:
        self.progress.setValue(int(min(done / max(total, 1), 0.99) * 1000))
        self.progress.setFormat(f"{done / 1e6:.0f} из {total / 1e6:.0f} МБ")

    def _finish(self) -> None:
        mode = self.selected_mode()
        if mode in ("hybrid", "accurate"):
            model_manager.activate_model(self.config_path, self.cfg, self.selected())
        model_manager.set_mode(self.config_path, mode, self._vosk_large())
        self.accept()

    def _tick(self) -> None:
        m = self._downloading
        if m is None or m == "vosk":
            return
        done = model_manager.dir_size(model_manager.model_path(self.cfg, m)) / 1e9
        frac = min(done / m.size_gb, 0.99) if m.size_gb else 0
        self.progress.setValue(int(frac * 1000))
        now = time.monotonic()
        self._speed_samples = [(t, d) for t, d in self._speed_samples if now - t < 10] + [(now, done)]
        (t0, d0), (t1, d1) = self._speed_samples[0], self._speed_samples[-1]
        speed = (d1 - d0) / (t1 - t0) if t1 > t0 else 0.0           # ГБ/с за последние ~10 с
        text = f"{done:.2f} из ~{m.size_gb:.1f} ГБ"
        if speed > 0:
            left = max(m.size_gb - done, 0) / speed
            text += f"  ·  {speed * 1000:.1f} МБ/с  ·  осталось ~{int(left // 60)} мин {int(left % 60)} с"
            if left > 30 * 60 and m.size_gb > 1.0:
                self.status.setText("Медленный интернет: загрузка займёт больше 30 минут. Можно отменить и "
                                    "выбрать модель поменьше (4-bit / Small) — качество чуть ниже.")
        self.progress.setFormat(text)

    def _on_finished(self, error: str) -> None:
        self._timer.stop()
        step, self._downloading = self._downloading, None
        if error:
            where = (stt_vosk.vosk_info(self._vosk_cfg()).url if step == "vosk" else step.repo)
            self.status.setText(f"<span style='color:#c62828'>Не удалось скачать модель: {error}</span><br>"
                                f"Проверьте интернет и повторите. Источник: {where}. Можно распаковать модель "
                                f"вручную в {model_manager.models_root(self.cfg)}.")
            self._plan = []
            for b in self.mode_group.buttons():
                b.setEnabled(True)
            self._update_buttons()
            return
        self.progress.setValue(1000)
        self.status.setText("Загружено. Приложение работает без интернета.")
        self._next_step()

    def reject(self) -> None:
        if self._downloading is not None:
            self.status.setText("Дождитесь окончания загрузки (или закройте приложение).")
            return
        super().reject()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape and self._downloading is not None:
            return
        super().keyPressEvent(e)
