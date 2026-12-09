"""HUD — компактная полупрозрачная «капсула» поверх всех окон (включая полноэкранные на macOS).

Окно не забирает фокус: на Windows WS_EX_NOACTIVATE, на macOS неактивирующая NSPanel.
Клик по кнопкам не уводит курсор из МИС/Word.
"""
from __future__ import annotations

import threading

from PyQt6.QtCore import QPoint, QRectF, QSettings, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMenu, QPushButton, QToolButton, QVBoxLayout, QWidget

STATUS_STYLE = {
    "loading": ("#1e88e5", "Загрузка модели"),
    "ready": ("#43a047", "Готов"),
    "recording": ("#e53935", "Запись"),
    "recognizing": ("#fb8c00", "Распознавание"),
    "paused": ("#9e9e9e", "Пауза"),
    "error": ("#8e24aa", "Ошибка"),
}

_CSS = """
QLabel { color: #e8eaed; font-size: 12px; }
QLabel#preview { color: #bdc1c6; font-size: 11px; }
QPushButton, QToolButton {
    background: rgba(255,255,255,0.10); color: #e8eaed; border: none; border-radius: 8px;
    font-size: 13px; padding: 0 7px;
}
QPushButton:hover, QToolButton:hover { background: rgba(255,255,255,0.20); }
QToolButton::menu-indicator { image: none; }
"""


class LevelMeter(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(52, 8)
        self._v = 0.0

    def set_level(self, v: float) -> None:
        self._v = v if v > self._v else self._v * 0.6 + v * 0.4
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(QRectF(self.rect()), 4, 4)
        if self._v > 0.01:
            color = QColor("#43a047") if self._v < 0.7 else QColor("#fb8c00") if self._v < 0.9 else QColor("#e53935")
            p.setBrush(color)
            w = max(4.0, self.width() * self._v)
            p.drawRoundedRect(QRectF(0, 0, w, self.height()), 4, 4)


class HudWidget(QWidget):
    def __init__(self, bridge, controller, platform, hotkeys_cfg, *, show_preview=True, on_show_qr=None,
                 menu_actions=()):
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(_CSS)
        self.ctrl = controller
        self.platform = platform
        self._drag_offset = None
        self._source = "local"

        self.dot = QLabel()
        self.dot.setFixedSize(12, 12)
        self.status_lbl = QLabel("…")
        self.status_lbl.setMinimumWidth(140)
        self.meter = LevelMeter()

        self.profile_btn = QToolButton()
        self.profile_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.profile_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.profile_btn.setFixedHeight(26)
        self.profile_btn.setToolTip("Медицинский профиль: словарь и макросы")
        self.profile_menu = QMenu(self)
        self.profile_btn.setMenu(self.profile_menu)

        hk = hotkeys_cfg
        self.mic_btn = self._button("●", f"Запись вкл/выкл ({hk.toggle}).\nУдерживайте {hk.push_to_talk} — Push-to-Talk.",
                                    controller.on_toggle)
        self.source_btn = self._button("🎙", "Источник звука: микрофон ПК / смартфон (Wi-Fi)", self._toggle_source)
        self.qr_btn = self._button("📱", "Подключить смартфон (QR-код)", on_show_qr or (lambda: None))
        self.qr_btn.setVisible(on_show_qr is not None)
        self.pause_btn = self._button("⏸", f"Пауза ({hk.pause})", controller.on_pause)
        self.held_btn = self._button("⤓", "Вставить задержанный текст в текущее окно", controller.insert_held)
        self.held_btn.hide()

        # меню «⋯»: настройки, смартфон, скрыть панель, ВЫХОД (значок в строке меню может скрываться
        # за «чёлкой» MacBook — выйти должно быть можно прямо с панели)
        self.menu = QMenu(self)
        for item in menu_actions:
            if item is None:
                self.menu.addSeparator()
                continue
            title, fn = item
            act = self.menu.addAction(title)
            act.triggered.connect(lambda _c=False, f=fn: f())
        self.more_btn = QToolButton()
        self.more_btn.setText("⋯")
        self.more_btn.setToolTip("Меню: настройки, смартфон, выход")
        self.more_btn.setFixedSize(30, 26)
        self.more_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_btn.setMenu(self.menu)
        self.more_btn.setVisible(bool(menu_actions))

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        for w in (self.dot, self.status_lbl, self.meter, self.profile_btn, self.mic_btn,
                  self.source_btn, self.qr_btn, self.pause_btn, self.held_btn, self.more_btn):
            top.addWidget(w)

        self.preview_lbl = QLabel("")
        self.preview_lbl.setObjectName("preview")
        self.preview_lbl.setVisible(show_preview)
        self.preview_lbl.setFixedWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 8, 14, 8)
        root.setSpacing(4)
        root.addLayout(top)
        root.addWidget(self.preview_lbl)

        self._error_timer = QTimer(self)
        self._error_timer.setSingleShot(True)
        self._error_timer.timeout.connect(lambda: self.preview_lbl.setStyleSheet(""))

        bridge.status_changed.connect(self._on_status)
        bridge.preview_changed.connect(self._on_preview)
        bridge.profiles_changed.connect(self._on_profiles)
        bridge.error_raised.connect(self._on_error)
        bridge.held_changed.connect(self.held_btn.setVisible)
        bridge.level_changed.connect(self.meter.set_level)
        bridge.source_changed.connect(self._on_source)
        bridge.phone_changed.connect(self._on_phone)
        bridge.partial_changed.connect(self._on_partial)

        self._on_status("loading", "")
        self.adjustSize()
        self._place_default()

    def _button(self, text: str, tip: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setToolTip(tip)
        btn.setFixedSize(30, 26)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.clicked.connect(lambda _checked=False, s=slot: s())
        return btn

    def _toggle_source(self) -> None:
        new = "local" if self._source == "mobile" else "mobile"
        threading.Thread(target=self.ctrl.set_source, args=(new,), daemon=True).start()

    def _place_default(self) -> None:
        pos = QSettings("MedDictate", "MedDictate").value("hud/pos")
        if isinstance(pos, QPoint) and any(sc.availableGeometry().contains(pos) for sc in QApplication.screens()):
            self.move(pos)                           # прошлое положение, если тот экран ещё подключён
            return
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(geo.center().x() - self.width() // 2, geo.top() + 12)

    # --- слоты ---------------------------------------------------------------------------
    def _on_status(self, status: str, detail: str) -> None:
        color, label = STATUS_STYLE.get(status, ("#9e9e9e", status))
        self.dot.setStyleSheet(f"background:{color}; border-radius:6px;")
        self.status_lbl.setText(label + (f" · {detail}" if detail else ""))
        self.pause_btn.setText("▶" if status == "paused" else "⏸")
        self.mic_btn.setStyleSheet("background:#c62828;" if status == "recording" else "")
        if status != "recording":
            self.meter.set_level(0.0)

    def _on_preview(self, text: str) -> None:
        self.preview_lbl.setStyleSheet("")
        flat = " ".join(text.split())
        self.preview_lbl.setText(self.preview_lbl.fontMetrics().elidedText(
            flat, Qt.TextElideMode.ElideLeft, self.preview_lbl.width()))

    def _on_partial(self, text: str) -> None:
        """Живой предпросмотр: серым курсивом, пока фраза не закончена."""
        if not self.preview_lbl.isVisible() and not text:
            return
        if text:
            self.preview_lbl.setVisible(True)
            self.preview_lbl.setStyleSheet("color:#9aa0a6; font-style: italic;")
            self.preview_lbl.setText(self.preview_lbl.fontMetrics().elidedText(
                "🎙 " + " ".join(text.split()), Qt.TextElideMode.ElideLeft, self.preview_lbl.width()))
        else:
            self.preview_lbl.setStyleSheet("")

    def contextMenuEvent(self, e) -> None:
        if self.menu.actions():
            self.menu.exec(e.globalPos())

    def _on_profiles(self, names: list, active: str) -> None:
        self.profile_menu.clear()
        for name in names:
            act = self.profile_menu.addAction(name)
            act.setCheckable(True)
            act.setChecked(name == active)
            act.triggered.connect(lambda _c=False, n=name: self.ctrl.switch_profile(n))
        self.profile_btn.setText(f"{active} ▾")

    def _on_source(self, source: str) -> None:
        self._source = source
        self.source_btn.setText("📲" if source == "mobile" else "🎙")
        self.source_btn.setToolTip("Источник: смартфон (Wi-Fi). Нажмите — микрофон ПК" if source == "mobile"
                                   else "Источник: микрофон ПК. Нажмите — смартфон (Wi-Fi)")

    def _on_phone(self, connected: bool, _info: str) -> None:
        self.qr_btn.setStyleSheet("background:#2e7d32;" if connected else "")
        self.qr_btn.setToolTip("Смартфон подключён" if connected else "Подключить смартфон (QR-код)")

    def _on_error(self, message: str) -> None:
        self.preview_lbl.setVisible(True)
        self.preview_lbl.setStyleSheet("color:#ffb74d;")
        self.preview_lbl.setText(message)
        self.preview_lbl.setToolTip(message)
        self._error_timer.start(8000)

    # --- отрисовка и перетаскивание ------------------------------------------------------
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(28, 29, 32, 225))
        r = QRectF(self.rect())
        p.drawRoundedRect(r, min(22.0, r.height() / 2), min(22.0, r.height() / 2))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.platform.prepare_hud(self)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e) -> None:
        if self._drag_offset is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, _e) -> None:
        if self._drag_offset is not None:
            QSettings("MedDictate", "MedDictate").setValue("hud/pos", self.pos())
        self._drag_offset = None
