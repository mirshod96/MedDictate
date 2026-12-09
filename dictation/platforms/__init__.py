"""Выбор платформенного слоя по текущей ОС."""
from __future__ import annotations

import sys

from .base import PermissionIssue, PlatformAPI


def get_platform() -> PlatformAPI:
    if sys.platform == "darwin":
        from .macos import MacPlatform
        return MacPlatform()
    if sys.platform == "win32":
        from .windows import WindowsPlatform
        return WindowsPlatform()
    from .windows import KeyboardLibPlatform
    return KeyboardLibPlatform()


__all__ = ["get_platform", "PlatformAPI", "PermissionIssue"]
