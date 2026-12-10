"""Потокобезопасный мост «контроллер/сервер → Qt»: методы вызываются из любых потоков,
Qt доставляет сигналы в GUI-поток через очередь событий."""
from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal


class UiBridge(QObject):
    status_changed = pyqtSignal(str, str)
    preview_changed = pyqtSignal(str)
    profiles_changed = pyqtSignal(list, str)
    error_raised = pyqtSignal(str)
    held_changed = pyqtSignal(bool)
    level_changed = pyqtSignal(float)
    source_changed = pyqtSignal(str)
    recording_changed = pyqtSignal(bool, str)
    phone_changed = pyqtSignal(bool, str)
    pairing_changed = pyqtSignal()
    partial_changed = pyqtSignal(str)
    permission_requested = pyqtSignal(str)
    show_requested = pyqtSignal()               # повторный запуск приложения → показать панель

    # --- приёмник событий контроллера ----------------------------------------------------
    def status(self, status: str, detail: str = "") -> None:
        self.status_changed.emit(status, detail)

    def preview(self, text: str) -> None:
        self.preview_changed.emit(text)

    def profiles(self, names: list, active: str) -> None:
        self.profiles_changed.emit(list(names), active)

    def error(self, message: str) -> None:
        self.error_raised.emit(message)

    def held(self, has_text: bool) -> None:
        self.held_changed.emit(has_text)

    def permission_needed(self, kind: str) -> None:
        self.permission_requested.emit(kind)

    def partial(self, text: str) -> None:
        self.partial_changed.emit(text or "")

    def level(self, value: float) -> None:
        self.level_changed.emit(float(value))

    def source(self, source: str) -> None:
        self.source_changed.emit(source)

    def recording(self, on: bool, source: str) -> None:
        self.recording_changed.emit(bool(on), source)

    def phone(self, connected: bool, info: str) -> None:
        self.phone_changed.emit(bool(connected), info or "")

    # --- колбэк мобильного сервера (QR/PIN обновились) -----------------------------------
    def pairing(self) -> None:
        self.pairing_changed.emit()
