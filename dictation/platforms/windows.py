"""Windows (и базовая поддержка Linux): библиотеки keyboard + pyperclip, WinAPI через ctypes."""
from __future__ import annotations

import ctypes
import logging
import os
import struct
import sys
import time
from typing import Optional

from .base import HotkeyBase, PlatformAPI

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"

KEYMAP = {
    "delete_word": "ctrl+backspace",
    "undo": "ctrl+z",
    "paste": "ctrl+v",
    "enter": "enter",
    "shift+enter": "shift+enter",
    "backspace": "backspace",
}
_MODIFIERS = ("ctrl", "alt", "shift", "windows")


class KeyboardLibHotkeys(HotkeyBase):
    def start(self) -> None:
        import keyboard
        sup = self.cfg.suppress
        if self.cfg.push_to_talk:
            keyboard.on_press_key(self.cfg.push_to_talk, lambda _e: self._ptt(True), suppress=sup)
            keyboard.on_release_key(self.cfg.push_to_talk, lambda _e: self._ptt(False), suppress=sup)
        if self.cfg.toggle:
            keyboard.add_hotkey(self.cfg.toggle, lambda: self._dispatch(self.on_toggle), suppress=sup)
        if self.cfg.pause:
            keyboard.add_hotkey(self.cfg.pause, lambda: self._dispatch(self.on_pause), suppress=sup)
        log.info("Горячие клавиши: PTT=%s, вкл/выкл=%s, пауза=%s",
                 self.cfg.push_to_talk, self.cfg.toggle, self.cfg.pause)

    def stop(self) -> None:
        try:
            import keyboard
            keyboard.unhook_all()
        except Exception:
            pass
        super().stop()


class KeyboardLibPlatform(PlatformAPI):
    """Linux/прочие: keyboard + pyperclip без системных расширений (keyboard на Linux требует root)."""
    name = "linux"

    @staticmethod
    def _kb():
        import keyboard
        return keyboard

    def wait_modifiers_released(self, timeout: float = 1.5) -> None:
        kb = self._kb()
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if not any(kb.is_pressed(m) for m in _MODIFIERS):
                    return
            except Exception:
                return
            time.sleep(0.02)

    def send_key(self, name: str) -> None:
        self._kb().send(KEYMAP.get(name, name))

    def type_text(self, text: str, cfg) -> None:
        self._kb().write(text, delay=cfg.typing_delay_ms / 1000.0)

    # переопределяется в WindowsPlatform
    def clipboard_has_non_text(self) -> bool:
        return False

    def set_clipboard_private(self, text: str) -> bool:
        return False

    def paste_text(self, text: str, cfg) -> None:
        if self.clipboard_has_non_text():          # картинку/файлы в буфере не трогаем — печатаем
            self.type_text(text, cfg)
            return
        import pyperclip
        saved = None
        if cfg.restore_clipboard:
            try:
                saved = pyperclip.paste()
            except Exception:
                saved = None
        if not (cfg.exclude_from_clipboard_history and self.set_clipboard_private(text)):
            pyperclip.copy(text)
        time.sleep(cfg.paste_delay_ms / 1000.0)
        self._kb().send(KEYMAP["paste"])
        time.sleep(cfg.restore_delay_ms / 1000.0)
        if saved is not None:
            try:
                if pyperclip.paste() == text:
                    pyperclip.copy(saved)
            except Exception:
                log.warning("Не удалось восстановить буфер обмена")

    def create_hotkeys(self, cfg, **callbacks):
        return KeyboardLibHotkeys(cfg, **callbacks)


# ---------------------------------------------------------------------------------------------
if IS_WINDOWS:
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    _user32.RegisterClipboardFormatW.restype = wintypes.UINT
    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    _user32.CountClipboardFormats.restype = ctypes.c_int
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _user32.SetWindowLongW.restype = ctypes.c_long
    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_GWL_EXSTYLE = -20
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080


def _alloc(data: bytes):
    handle = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
    if not handle:
        raise OSError("GlobalAlloc failed")
    ptr = _kernel32.GlobalLock(handle)
    ctypes.memmove(ptr, data, len(data))
    _kernel32.GlobalUnlock(handle)
    return handle


class WindowsPlatform(KeyboardLibPlatform):
    name = "windows"

    def get_focus_target(self) -> Optional[int]:
        # только дескриптор: заголовок окна не читаем — там бывает ФИО пациента
        hwnd = _user32.GetForegroundWindow()
        return int(hwnd) if hwnd else None

    def is_self_focused(self) -> bool:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()

    def clipboard_has_non_text(self) -> bool:
        try:
            return _user32.CountClipboardFormats() > 0 and not _user32.IsClipboardFormatAvailable(_CF_UNICODETEXT)
        except Exception:
            return False

    def set_clipboard_private(self, text: str) -> bool:
        """Текст + пометки: не сохранять в журнал Win+V, не синхронизировать в облако,
        игнорировать мониторам буфера обмена."""
        for _ in range(10):
            if _user32.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            return False
        try:
            if not _user32.EmptyClipboard():
                return False
            h = _alloc((text + "\0").encode("utf-16-le"))
            if not _user32.SetClipboardData(_CF_UNICODETEXT, h):
                _kernel32.GlobalFree(h)
                return False
            for fmt_name, payload in (
                ("ExcludeClipboardContentFromMonitorProcessing", b"\0"),
                ("CanIncludeInClipboardHistory", struct.pack("<I", 0)),
                ("CanUploadToCloudClipboard", struct.pack("<I", 0)),
            ):
                fmt = _user32.RegisterClipboardFormatW(fmt_name)
                if fmt:
                    hh = _alloc(payload)
                    if not _user32.SetClipboardData(fmt, hh):
                        _kernel32.GlobalFree(hh)
            return True
        except OSError:
            log.exception("Ошибка записи в буфер обмена")
            return False
        finally:
            _user32.CloseClipboard()

    def prepare_hud(self, widget) -> None:
        """Окно HUD не получает фокус при клике — текст продолжает идти в МИС/Word."""
        hwnd = int(widget.winId())
        style = _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        _user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
