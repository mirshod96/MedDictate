"""Выбор и загрузка модели распознавания (мастер первого запуска и пункт «Модель распознавания…»)."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QButtonGroup, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                             QRadioButton, QVBoxLayout)

from .. import APP_NAME, model_manager
from ..config import AppConfig


class _Signals(QObject):
    finished = pyqtSignal(str)       # "" — успех, иначе текст ошибки


class ModelDialog(QDialog):
    def __init__(self, cfg: AppConfig, config_path: Path, *, first_run: bool = False, parent=None):
        super().__init__(parent)
        self.cfg, self.config_path = cfg, config_path
        self.backend = cfg.stt.resolved_backend()
        self.models = model_manager.CATALOG[self.backend]
        self._downloading = None
        self._signals = _Signals()
        self._signals.finished.connect(self._on_finished)
        self.setWindowTitle(f"{APP_NAME} — модель распознавания")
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
        engine = "Apple MLX (Metal GPU)" if self.backend == "mlx" else "faster-whisper (NVIDIA CUDA или процессор)"
        lay.addWidget(QLabel(f"Движок: <b>{engine}</b>"))

        self.group = QButtonGroup(self)
        installed = {m.repo for m in model_manager.installed_models(cfg)}
        current = model_manager.configured_model_ref(cfg)
        for i, m in enumerate(self.models):
            mark = "  ✓ скачана" if m.repo in installed else ""
            rb = QRadioButton(f"{m.title} — {m.size_gb:.1f} ГБ{mark}")
            rb.setToolTip(m.repo)
            note = QLabel(m.note)
            note.setStyleSheet("color: gray; margin-left: 24px;")
            self.group.addButton(rb, i)
            lay.addWidget(rb)
            lay.addWidget(note)
            if m.folder in current or (i == 0 and not self.group.checkedButton()):
                rb.setChecked(True)
        self.group.idToggled.connect(lambda *_: self._update_buttons())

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

    def selected(self) -> model_manager.ModelInfo:
        return self.models[max(self.group.checkedId(), 0)]

    def _update_buttons(self) -> None:
        m = self.selected()
        have = model_manager.is_model_dir(model_manager.model_path(self.cfg, m))
        self.ok_btn.setText("Использовать" if have else "Скачать и использовать")

    def _on_ok(self) -> None:
        m = self.selected()
        if model_manager.is_model_dir(model_manager.model_path(self.cfg, m)):
            model_manager.activate_model(self.config_path, self.cfg, m)
            self.accept()
            return
        self._downloading = m
        for b in self.group.buttons():
            b.setEnabled(False)
        self.ok_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, 1000)
        self._speed_samples = []
        self.status.setText(f"Загрузка {m.repo}… Нужна только один раз; при обрыве загрузка продолжится "
                            "с места остановки.")
        model_manager.download(self.cfg, m, lambda err: self._signals.finished.emit(err or ""))
        self._timer.start(500)

    def _tick(self) -> None:
        m = self._downloading
        if m is None:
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
        m, self._downloading = self._downloading, None
        if error:
            self.status.setText(f"<span style='color:#c62828'>Не удалось скачать модель: {error}</span><br>"
                                "Проверьте интернет и повторите. Можно скопировать папку модели вручную в "
                                f"{model_manager.models_root(self.cfg)}.")
            for b in self.group.buttons():
                b.setEnabled(True)
            self.ok_btn.setEnabled(True)
            return
        self.progress.setValue(1000)
        model_manager.activate_model(self.config_path, self.cfg, m)
        self.status.setText("Модель загружена. Приложение теперь работает без интернета.")
        self.accept()

    def reject(self) -> None:
        if self._downloading is not None:
            self.status.setText("Дождитесь окончания загрузки (или закройте приложение).")
            return
        super().reject()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape and self._downloading is not None:
            return
        super().keyPressEvent(e)
