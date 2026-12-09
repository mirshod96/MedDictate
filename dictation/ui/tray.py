"""Меню в строке меню macOS / в системном трее Windows."""
from __future__ import annotations

import sys
import threading

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QActionGroup, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .hud import STATUS_STYLE

IS_MAC = sys.platform == "darwin"


def status_icon(color: str, recording: bool = False) -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(QRectF(14, 14, 36, 36) if not recording else QRectF(8, 8, 48, 48))
    p.end()
    return QIcon(pix)


class TrayMenu:
    def __init__(self, app: QApplication, bridge, controller, hud, *, on_show_qr=None, on_permissions=None,
                 extra=()):
        self.ctrl = controller
        self.hud = hud
        self.tray = QSystemTrayIcon(status_icon("#1e88e5"), app)
        self.tray.setToolTip("MedDictate")
        menu = QMenu()
        self.menu = menu

        self.status_act = menu.addAction("Загрузка модели…")
        self.status_act.setEnabled(False)
        menu.addSeparator()
        self._add(menu, "Запись вкл/выкл", controller.on_toggle)
        self.pause_act = self._add(menu, "Пауза", controller.on_pause)

        src_menu = menu.addMenu("Источник звука")
        group = QActionGroup(src_menu)
        group.setExclusive(True)
        self.src_actions = {}
        for key, title in (("local", "Локальный микрофон ПК"), ("mobile", "Смартфон (Wi-Fi)")):
            act = src_menu.addAction(title)
            act.setCheckable(True)
            group.addAction(act)
            act.triggered.connect(lambda _c=False, k=key: threading.Thread(
                target=controller.set_source, args=(k,), daemon=True).start())
            self.src_actions[key] = act

        self.profile_menu = menu.addMenu("Профиль")
        qr = self._add(menu, "Подключить смартфон (QR-код)…", on_show_qr or (lambda: None))
        qr.setEnabled(on_show_qr is not None)
        menu.addSeparator()
        self.hud_act = menu.addAction("Показывать панель (HUD)")
        self.hud_act.setCheckable(True)
        self.hud_act.setChecked(hud.isVisible())
        self.hud_act.toggled.connect(hud.setVisible)
        if on_permissions is not None:
            self._add(menu, "Проверить разрешения macOS…", on_permissions)
        menu.addSeparator()
        for title, fn in extra:                     # «Настройки…», «Модель…», «О программе»
            self._add(menu, title, fn)
        if extra:
            menu.addSeparator()
        self._add(menu, "Выход", app.quit)

        self.tray.setContextMenu(menu)
        if not IS_MAC:   # на Windows клик по иконке трея показывает/скрывает HUD
            self.tray.activated.connect(self._on_activated)

        bridge.status_changed.connect(self._on_status)
        bridge.profiles_changed.connect(self._on_profiles)
        bridge.source_changed.connect(lambda s: self.src_actions[s].setChecked(True) if s in self.src_actions else None)
        self.tray.show()

    @staticmethod
    def _add(menu: QMenu, title: str, fn):
        act = menu.addAction(title)
        act.triggered.connect(lambda _c=False: fn())
        return act

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.hud.setVisible(not self.hud.isVisible())
            self.hud_act.setChecked(self.hud.isVisible())

    def _on_status(self, status: str, detail: str) -> None:
        color, label = STATUS_STYLE.get(status, ("#9e9e9e", status))
        text = label + (f" · {detail}" if detail else "")
        self.status_act.setText(text)
        self.tray.setToolTip(f"MedDictate — {text}")
        self.tray.setIcon(status_icon(color, status == "recording"))
        self.pause_act.setText("Продолжить" if status == "paused" else "Пауза")

    def _on_profiles(self, names: list, active: str) -> None:
        self.profile_menu.clear()
        for name in names:
            act = self.profile_menu.addAction(name)
            act.setCheckable(True)
            act.setChecked(name == active)
            act.triggered.connect(lambda _c=False, n=name: self.ctrl.switch_profile(n))
