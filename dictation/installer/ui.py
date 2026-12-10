"""Современный анимированный установщик / деинсталлятор MedDictate (PyQt6).

Безрамочное окно со скруглёнными углами и тенью, «живой» градиентный фон, «дышащий» логотип,
плавные переходы экранов, кольцо прогресса, этапы с анимированными галочками, рисующаяся
галочка на экране «Готово». Логика установки — в ops.py (выполняется в отдельном потоке).
"""
from __future__ import annotations

import math
import sys
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import (QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QThread,
                          QTimer, QVariantAnimation, pyqtSignal)
from PyQt6.QtGui import (QBrush, QColor, QConicalGradient, QFont, QIcon, QLinearGradient, QPainter, QPainterPath,
                         QPen, QPixmap, QRadialGradient)
from PyQt6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QFrame, QGraphicsDropShadowEffect,
                             QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedWidget,
                             QVBoxLayout, QWidget)

from .. import APP_NAME, __version__
from . import ops

ACCENT = QColor("#3D7BFF")
ACCENT2 = QColor("#8B5CF6")
OK_GREEN = QColor("#22C55E")
ERR_RED = QColor("#EF4444")
TEXT = "#EEF2FF"
MUTED = "#9AA4C7"
FONT_FAMILIES = ["Segoe UI Variable Display", "Segoe UI", "SF Pro Display", "Helvetica Neue", "Arial"]

CSS = f"""
QWidget {{ color: {TEXT}; font-size: 14px; }}
QLabel#title {{ font-size: 30px; font-weight: 700; letter-spacing: 0.5px; }}
QLabel#subtitle {{ color: {MUTED}; font-size: 14px; }}
QLabel#muted {{ color: {MUTED}; font-size: 12px; }}
QLabel#chip {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.08);
               border-radius: 12px; padding: 7px 12px; font-size: 12.5px; }}
QPushButton#primary {{
    border: none; border-radius: 22px; padding: 0 34px; min-height: 44px; font-size: 15px; font-weight: 600;
    color: white; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3D7BFF, stop:1 #8B5CF6); }}
QPushButton#primary:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5A8FFF, stop:1 #9D74FA); }}
QPushButton#primary:pressed {{ background: #2F64D9; }}
QPushButton#primary:disabled {{ background: rgba(255,255,255,0.12); color: rgba(255,255,255,0.4); }}
QPushButton#ghost {{ border: 1px solid rgba(255,255,255,0.16); border-radius: 22px; padding: 0 24px; min-height: 44px;
                     background: rgba(255,255,255,0.04); }}
QPushButton#ghost:hover {{ background: rgba(255,255,255,0.10); }}
QPushButton#link {{ border: none; background: transparent; color: {MUTED}; font-size: 13px; padding: 4px; }}
QPushButton#link:hover {{ color: {TEXT}; }}
QPushButton#close {{ border: none; background: transparent; color: {MUTED}; font-size: 16px; border-radius: 14px; }}
QPushButton#close:hover {{ background: rgba(239,68,68,0.85); color: white; }}
QLineEdit {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12); border-radius: 10px;
             padding: 8px 10px; color: {TEXT}; selection-background-color: #3D7BFF; }}
QCheckBox {{ spacing: 10px; font-size: 13.5px; }}
QCheckBox::indicator {{ width: 20px; height: 20px; border-radius: 6px; border: 1.5px solid rgba(255,255,255,0.35);
                        background: rgba(255,255,255,0.04); }}
QCheckBox::indicator:checked {{ background: #3D7BFF; border-color: #3D7BFF; image: url(__CHECK__); }}
QFrame#panel {{ background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.08); border-radius: 16px; }}
"""


def _check_icon_path() -> str:
    """Белая галочка для отмеченных флажков (рисуется один раз во временную папку)."""
    import tempfile
    path = Path(tempfile.gettempdir()) / "meddictate_setup_check.png"
    if not path.exists():
        pix = QPixmap(40, 40)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("white"), 5.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        path_ = QPainterPath(QPointF(9, 21))
        path_.lineTo(17, 29)
        path_.lineTo(31, 12)
        p.drawPath(path_)
        p.end()
        pix.save(str(path))
    return path.as_posix()


def app_font(size: float = 10, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont()
    f.setFamilies(FONT_FAMILIES)
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


def icon_pixmap() -> QPixmap:
    from ..paths import resource
    pix = QPixmap(str(resource("assets", "icon.png")))
    return pix if not pix.isNull() else QPixmap(256, 256)


# =============================================================================================
# Анимированные элементы
# =============================================================================================
class Backdrop(QWidget):
    """Тёмная «стеклянная» подложка с медленно плавающими цветными свечениями."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._t = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)                          # ~30 кадров/с, нагрузка минимальная

    def _tick(self) -> None:
        self._t += 0.033
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(r, 18, 18)
        p.setClipPath(clip)
        base = QLinearGradient(r.topLeft(), r.bottomRight())
        base.setColorAt(0, QColor("#0B1022"))
        base.setColorAt(1, QColor("#141B3A"))
        p.fillRect(r, base)
        w, h, t = r.width(), r.height(), self._t
        for (cx, cy, rad, color, sx, sy) in (
            (0.20 + 0.10 * math.sin(t * 0.35), 0.25 + 0.08 * math.cos(t * 0.42), 0.55, ACCENT, 1.0, 1.0),
            (0.85 + 0.08 * math.cos(t * 0.30), 0.80 + 0.10 * math.sin(t * 0.38), 0.60, ACCENT2, 1.0, 1.0),
            (0.55 + 0.15 * math.sin(t * 0.22 + 1.3), 0.05 + 0.06 * math.cos(t * 0.27), 0.40, QColor("#06B6D4"), 1, 1),
        ):
            g = QRadialGradient(QPointF(cx * w, cy * h), rad * max(w, h))
            c = QColor(color)
            c.setAlpha(70)
            g.setColorAt(0, c)
            c.setAlpha(0)
            g.setColorAt(1, c)
            p.fillRect(r, QBrush(g))
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 18, 18)


class BreathingLogo(QWidget):
    """Иконка приложения с мягким «дыханием» и светящимся ореолом."""

    def __init__(self, size: int = 112, parent=None):
        super().__init__(parent)
        self.setFixedSize(size + 40, size + 40)
        self._pix = icon_pixmap()
        self._size = size
        self._t = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    def _tick(self) -> None:
        self._t += 0.033
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        c = QPointF(self.width() / 2, self.height() / 2)
        pulse = 0.5 + 0.5 * math.sin(self._t * 1.8)
        glow = QRadialGradient(c, self._size * 0.78)
        col = QColor(ACCENT)
        col.setAlpha(int(60 + 60 * pulse))
        glow.setColorAt(0.55, col)
        col.setAlpha(0)
        glow.setColorAt(1, col)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(c, self._size * 0.78, self._size * 0.78)
        s = self._size * (1.0 + 0.025 * math.sin(self._t * 1.8))
        p.drawPixmap(QRectF(c.x() - s / 2, c.y() - s / 2, s, s), self._pix, QRectF(self._pix.rect()))


class ProgressRing(QWidget):
    """Кольцо прогресса с градиентом; значение меняется плавно, в начале — вращение."""

    def __init__(self, size: int = 150, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._value = 0.0
        self._target = 0.0
        self._spin = 0.0
        self.indeterminate = True
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(16)

    def set_value(self, v: float) -> None:
        self.indeterminate = False
        self._target = max(0.0, min(1.0, v))

    def _tick(self) -> None:
        self._value += (self._target - self._value) * 0.12      # мягкое «догоняние»
        self._spin = (self._spin + 4.0) % 360
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pad = 10
        r = QRectF(pad, pad, self.width() - 2 * pad, self.height() - 2 * pad)
        track = QPen(QColor(255, 255, 255, 30), 10)
        track.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(track)
        p.drawEllipse(r)
        grad = QConicalGradient(r.center(), 90 - self._spin if self.indeterminate else 90)
        grad.setColorAt(0.0, ACCENT)
        grad.setColorAt(0.5, ACCENT2)
        grad.setColorAt(1.0, ACCENT)
        pen = QPen(QBrush(grad), 10)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        if self.indeterminate:
            p.drawArc(r, int((90 - self._spin) * 16), int(-100 * 16))
        else:
            span = -360 * self._value
            if abs(span) > 0.5:
                p.drawArc(r, 90 * 16, int(span * 16))
            p.setPen(QColor(TEXT))
            p.setFont(app_font(20, QFont.Weight.DemiBold))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"{int(round(self._value * 100))}%")


class StepRow(QWidget):
    """Этап установки: ожидание → выполняется (вращение) → готово (галочка «выпрыгивает»)."""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setFixedHeight(30)
        self.text = text
        self.state = "pending"
        self._spin = 0.0
        self._pop = 0.0
        self._anim = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=420)
        self._anim.setEasingCurve(QEasingCurve.Type.OutBack)
        self._anim.valueChanged.connect(self._on_pop)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def _on_pop(self, v) -> None:
        self._pop = float(v)
        self.update()

    def _tick(self) -> None:
        self._spin = (self._spin + 9) % 360
        self.update()

    def set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        if state == "active":
            self._timer.start(16)
        else:
            self._timer.stop()
        if state == "done":
            self._anim.start()
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(13, self.height() / 2)
        if self.state == "pending":
            p.setPen(QPen(QColor(255, 255, 255, 70), 2))
            p.drawEllipse(c, 7, 7)
        elif self.state == "active":
            p.setPen(QPen(QColor(255, 255, 255, 40), 2.5))
            p.drawEllipse(c, 8, 8)
            pen = QPen(ACCENT, 2.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(QRectF(c.x() - 8, c.y() - 8, 16, 16), int(-self._spin * 16), int(110 * 16))
        else:
            s = max(0.0, self._pop)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(OK_GREEN)
            p.drawEllipse(c, 9 * s, 9 * s)
            if s > 0.4:
                pen = QPen(QColor("white"), 2.2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                path = QPainterPath(QPointF(c.x() - 4 * s, c.y()))
                path.lineTo(c.x() - 1 * s, c.y() + 3 * s)
                path.lineTo(c.x() + 4.5 * s, c.y() - 3.5 * s)
                p.drawPath(path)
        color = {"pending": MUTED, "active": TEXT, "done": "#C7F9D4"}[self.state]
        p.setPen(QColor(color))
        p.setFont(app_font(10.5, QFont.Weight.DemiBold if self.state == "active" else QFont.Weight.Normal))
        p.drawText(QRectF(34, 0, self.width() - 34, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text)


class DrawnCheck(QWidget):
    """Круг и галочка, которые «рисуются» на экране завершения."""

    def __init__(self, color: QColor = OK_GREEN, cross: bool = False, size: int = 120, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.color, self.cross = color, cross
        self._v = 0.0
        self._anim = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=1100)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.valueChanged.connect(lambda v: (setattr(self, "_v", float(v)), self.update()))

    def play(self) -> None:
        self._anim.stop()
        self._v = 0.0
        self._anim.start()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pad = 8
        r = QRectF(pad, pad, self.width() - 2 * pad, self.height() - 2 * pad)
        circle = min(1.0, self._v / 0.55)
        mark = max(0.0, (self._v - 0.45) / 0.55)
        glow = QColor(self.color)
        glow.setAlpha(int(40 * circle))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(r)
        pen = QPen(self.color, 6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(r, 90 * 16, int(-360 * circle * 16))
        if mark <= 0:
            return
        cx, cy, k = r.center().x(), r.center().y(), r.width() / 100
        if self.cross:
            segs = [(QPointF(cx - 18 * k, cy - 18 * k), QPointF(cx + 18 * k, cy + 18 * k)),
                    (QPointF(cx + 18 * k, cy - 18 * k), QPointF(cx - 18 * k, cy + 18 * k))]
        else:
            a, b, c = QPointF(cx - 22 * k, cy + 1 * k), QPointF(cx - 6 * k, cy + 17 * k), QPointF(cx + 24 * k, cy - 15 * k)
            segs = [(a, b), (b, c)]
        total = len(segs)
        for i, (s0, s1) in enumerate(segs):
            local = min(1.0, max(0.0, mark * total - i))
            if local > 0:
                p.drawLine(s0, s0 + (s1 - s0) * local)


# =============================================================================================
# Переходы между экранами
# =============================================================================================
class AnimatedStack(QStackedWidget):
    def slide_to(self, index: int) -> None:
        if index == self.currentIndex():
            return
        page = self.widget(index)
        self.setCurrentIndex(index)
        eff = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(eff)
        fade = QPropertyAnimation(eff, b"opacity", page)
        fade.setDuration(420)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        end = page.pos()
        slide = QPropertyAnimation(page, b"pos", page)
        slide.setDuration(420)
        slide.setStartValue(end + QPoint(42, 0))
        slide.setEndValue(end)
        slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        fade.finished.connect(lambda: page.setGraphicsEffect(None))
        fade.start()
        slide.start()


def fade_in_children(widgets: list, delay_ms: int = 90) -> None:
    """Элементы появляются по очереди (лёгкий «каскад»)."""
    for i, w in enumerate(widgets):
        eff = QGraphicsOpacityEffect(w)
        eff.setOpacity(0.0)
        w.setGraphicsEffect(eff)
        anim = QPropertyAnimation(eff, b"opacity", w)
        anim.setDuration(380)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda w=w: w.setGraphicsEffect(None))
        QTimer.singleShot(150 + i * delay_ms, anim.start)


# =============================================================================================
# Рабочий поток
# =============================================================================================
class Worker(QThread):
    progress = pyqtSignal(int, float, str)
    failed = pyqtSignal(str)
    finished_ok = pyqtSignal(str)

    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args
        self.cancel_requested = False
        self._last = 0.0

    def _progress(self, step: int, frac: float, text: str) -> None:
        now = time.monotonic()
        if frac >= 1.0 or now - self._last > 0.05:        # не чаще 20 раз в секунду
            self._last = now
            self.progress.emit(step, frac, text)

    def run(self) -> None:
        try:
            result = self.fn(*self.args, self._progress, *([lambda: self.cancel_requested]
                                                           if self.fn is ops.install else []))
            self.finished_ok.emit(str(result or ""))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


# =============================================================================================
# Окно
# =============================================================================================
class SetupWindow(QWidget):
    PAGE_WELCOME, PAGE_PROGRESS, PAGE_DONE, PAGE_ERROR = range(4)

    def __init__(self, payload: Optional[Path] = None, uninstall_dir: Optional[Path] = None):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle(f"{APP_NAME} — {'удаление' if uninstall_dir else 'установка'}")
        self.setWindowIcon(QIcon(icon_pixmap()))
        self.setStyleSheet(CSS.replace("__CHECK__", _check_icon_path()))
        self.setFont(app_font(10))
        self.uninstall_mode = uninstall_dir is not None
        self.payload = payload
        self.target = uninstall_dir or ops.default_install_dir()
        self.existing = None if self.uninstall_mode else ops.find_existing()
        if self.existing:
            self.target = self.existing["dir"]
        self.info = ops.read_payload_info(payload) if payload else None
        self.worker: Optional[Worker] = None
        self._drag: Optional[QPoint] = None
        self.exe_path: Optional[Path] = None

        self.resize(QSize(760, 520))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        self.backdrop = Backdrop()
        shadow = QGraphicsDropShadowEffect(self.backdrop)
        shadow.setBlurRadius(36)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 150))
        self.backdrop.setGraphicsEffect(shadow)
        outer.addWidget(self.backdrop)

        root = QVBoxLayout(self.backdrop)
        root.setContentsMargins(28, 14, 18, 24)
        top = QHBoxLayout()
        brand = QLabel(f"{APP_NAME} · {'удаление' if self.uninstall_mode else 'установка'}")
        brand.setObjectName("muted")
        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("close")
        self.close_btn.setFixedSize(30, 30)
        self.close_btn.clicked.connect(self._on_close_clicked)
        top.addWidget(brand)
        top.addStretch(1)
        top.addWidget(self.close_btn)
        root.addLayout(top)

        self.stack = AnimatedStack()
        root.addWidget(self.stack, 1)
        self.stack.addWidget(self._welcome_page())
        self.stack.addWidget(self._progress_page())
        self.stack.addWidget(self._done_page())
        self.stack.addWidget(self._error_page())

    # --- экраны --------------------------------------------------------------------------
    def _welcome_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        left = QVBoxLayout()
        left.addStretch(1)
        self.logo = BreathingLogo(118)
        left.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignCenter)
        left.addStretch(1)
        lay.addLayout(left, 0)
        lay.addSpacing(16)

        right = QVBoxLayout()
        right.addStretch(1)
        title = QLabel(APP_NAME)
        title.setObjectName("title")
        version = self.info.version if self.info else __version__
        if self.uninstall_mode:
            sub_text = "Удалить программу с этого компьютера?"
        elif self.existing:
            sub_text = f"Обновление {self.existing['version']} → {version}"
        else:
            sub_text = f"Медицинская голосовая диктовка · версия {version}"
        subtitle = QLabel(sub_text)
        subtitle.setObjectName("subtitle")
        right.addWidget(title)
        right.addWidget(subtitle)
        right.addSpacing(16)

        chips_widgets = []
        if not self.uninstall_mode:
            for text in ("🔒  Распознавание прямо на компьютере", "⚡  Живой ввод текста в МИС и Word",
                         "📱  Смартфон как беспроводной микрофон"):
                chip = QLabel(text)
                chip.setObjectName("chip")
                right.addWidget(chip, 0, Qt.AlignmentFlag.AlignLeft)
                right.addSpacing(6)
                chips_widgets.append(chip)
            right.addSpacing(10)
            right.addWidget(self._options_panel())
        else:
            self.remove_data = QCheckBox(f"Удалить также модели, словари и настройки\n({ops.user_data_dir()})")
            right.addWidget(self.remove_data)
        right.addSpacing(18)

        buttons = QHBoxLayout()
        if not self.uninstall_mode:
            self.options_btn = QPushButton("Параметры установки ▾")
            self.options_btn.setObjectName("link")
            self.options_btn.clicked.connect(self._toggle_options)
            buttons.addWidget(self.options_btn)
        buttons.addStretch(1)
        if self.uninstall_mode:
            cancel = QPushButton("Отмена")
            cancel.setObjectName("ghost")
            cancel.clicked.connect(self._fade_out_and_quit)
            buttons.addWidget(cancel)
            buttons.addSpacing(10)
        self.main_btn = QPushButton("Удалить" if self.uninstall_mode else ("Обновить" if self.existing else "Установить"))
        self.main_btn.setObjectName("primary")
        self.main_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.main_btn.clicked.connect(self._start)
        buttons.addWidget(self.main_btn)
        right.addLayout(buttons)
        right.addStretch(1)
        lay.addLayout(right, 1)
        fade_in_children([title, subtitle, *chips_widgets, self.main_btn])
        return page

    def _options_panel(self) -> QWidget:
        self.options = QFrame()
        self.options.setObjectName("panel")
        lay = QVBoxLayout(self.options)
        lay.setContentsMargins(14, 12, 14, 12)
        row = QHBoxLayout()
        self.path_edit = QLineEdit(str(self.target))
        self.path_edit.setReadOnly(True)
        change = QPushButton("Изменить…")
        change.setObjectName("link")
        change.clicked.connect(self._choose_dir)
        change.setEnabled(self.existing is None)
        row.addWidget(self.path_edit, 1)
        row.addWidget(change)
        lay.addLayout(row)
        self.desktop_cb = QCheckBox("Ярлык на рабочем столе")
        self.desktop_cb.setChecked(True)
        self.autostart_cb = QCheckBox("Запускать вместе с Windows")
        lay.addWidget(self.desktop_cb)
        lay.addWidget(self.autostart_cb)
        need = (self.info.unpacked_bytes if self.info else 0) / 1e9
        self.space_lbl = QLabel(f"Требуется {need:.1f} ГБ · свободно {ops.free_bytes(self.target) / 1e9:.0f} ГБ · "
                                "права администратора не нужны")
        self.space_lbl.setObjectName("muted")
        lay.addWidget(self.space_lbl)
        self.options.setMaximumHeight(0)
        self._options_open = False
        return self.options

    def _toggle_options(self) -> None:
        self._options_open = not self._options_open
        anim = QPropertyAnimation(self.options, b"maximumHeight", self)
        anim.setDuration(320)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self.options.height())
        anim.setEndValue(self.options.sizeHint().height() if self._options_open else 0)
        anim.start()
        self._options_anim = anim
        self.options_btn.setText("Параметры установки ▴" if self._options_open else "Параметры установки ▾")

    def _choose_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Папка установки", str(self.target.parent))
        if chosen:
            path = Path(chosen)
            if path.name.lower() != APP_NAME.lower():
                path = path / APP_NAME
            self.target = path
            self.path_edit.setText(str(path))
            self.space_lbl.setText(f"Свободно {ops.free_bytes(path) / 1e9:.0f} ГБ")

    def _progress_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(10, 0, 10, 0)
        self.ring = ProgressRing(170)
        lay.addWidget(self.ring, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addSpacing(34)
        col = QVBoxLayout()
        col.addStretch(1)
        self.progress_title = QLabel("Удаление…" if self.uninstall_mode else "Установка…")
        self.progress_title.setObjectName("title")
        self.progress_title.setStyleSheet("font-size: 24px;")
        self.progress_text = QLabel("")
        self.progress_text.setObjectName("subtitle")
        col.addWidget(self.progress_title)
        col.addWidget(self.progress_text)
        col.addSpacing(14)
        steps = ["Удаление"] if self.uninstall_mode else ops.STEPS
        self.step_rows = [StepRow(s) for s in steps]
        for row in self.step_rows:
            col.addWidget(row)
        col.addStretch(1)
        lay.addLayout(col, 1)
        return page

    def _done_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addStretch(1)
        self.check = DrawnCheck(OK_GREEN, size=124)
        lay.addWidget(self.check, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addSpacing(10)
        self.done_title = QLabel("MedDictate удалён" if self.uninstall_mode else "Готово!")
        self.done_title.setObjectName("title")
        self.done_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.done_text = QLabel("" if self.uninstall_mode else
                                "MedDictate установлен. При первом запуске он предложит скачать модель\n"
                                "распознавания — один раз, дальше всё работает без интернета.")
        self.done_text.setObjectName("subtitle")
        self.done_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.done_title)
        lay.addWidget(self.done_text)
        lay.addSpacing(18)
        row = QHBoxLayout()
        row.addStretch(1)
        self.launch_cb = QCheckBox("Запустить MedDictate")
        self.launch_cb.setChecked(True)
        self.launch_cb.setVisible(not self.uninstall_mode)
        row.addWidget(self.launch_cb)
        row.addSpacing(18)
        finish = QPushButton("Готово")
        finish.setObjectName("primary")
        finish.setCursor(Qt.CursorShape.PointingHandCursor)
        finish.clicked.connect(self._finish)
        row.addWidget(finish)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        return page

    def _error_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addStretch(1)
        self.cross = DrawnCheck(ERR_RED, cross=True, size=110)
        lay.addWidget(self.cross, 0, Qt.AlignmentFlag.AlignCenter)
        t = QLabel("Не получилось")
        t.setObjectName("title")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.error_text = QLabel("")
        self.error_text.setObjectName("subtitle")
        self.error_text.setWordWrap(True)
        self.error_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(t)
        lay.addWidget(self.error_text)
        lay.addSpacing(16)
        row = QHBoxLayout()
        row.addStretch(1)
        retry = QPushButton("Повторить")
        retry.setObjectName("primary")
        retry.clicked.connect(lambda: self.stack.slide_to(self.PAGE_WELCOME))
        close = QPushButton("Закрыть")
        close.setObjectName("ghost")
        close.clicked.connect(self._fade_out_and_quit)
        row.addWidget(close)
        row.addSpacing(10)
        row.addWidget(retry)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        return page

    # --- действия ------------------------------------------------------------------------
    def _start(self) -> None:
        for r in self.step_rows:
            r.set_state("pending")
        self.ring.indeterminate = True
        self.ring.set_value(0.0)
        self.ring.indeterminate = True
        self.stack.slide_to(self.PAGE_PROGRESS)
        if self.uninstall_mode:
            self.worker = Worker(ops.uninstall, self.target, self.remove_data.isChecked())
        else:
            opts = ops.InstallOptions(target_dir=self.target, desktop_shortcut=self.desktop_cb.isChecked(),
                                      autostart=self.autostart_cb.isChecked())
            self.worker = Worker(ops.install, self.payload, opts)
        self.worker.progress.connect(self._on_progress)
        self.worker.failed.connect(self._on_failed)
        self.worker.finished_ok.connect(self._on_done)
        QTimer.singleShot(450, self.worker.start)            # дать доиграть переходу

    def _on_progress(self, step: int, frac: float, text: str) -> None:
        for i, row in enumerate(self.step_rows):
            row.set_state("done" if i < step else "active" if i == step else "pending")
        if frac >= 1.0 and step < len(self.step_rows):
            self.step_rows[step].set_state("done")
        n = len(self.step_rows)
        weights = [0.05, 0.85, 0.05, 0.05] if n == 4 else [1.0]
        overall = sum(weights[:step]) + weights[step] * frac if step < n else 1.0
        if step >= 1 or self.uninstall_mode:
            self.ring.set_value(overall)
        self.progress_text.setText(text)

    def _on_done(self, result: str) -> None:
        for row in self.step_rows:
            row.set_state("done")
        self.ring.set_value(1.0)
        self.exe_path = Path(result) if result else None
        QTimer.singleShot(650, self._show_done)

    def _show_done(self) -> None:
        self.stack.slide_to(self.PAGE_DONE)
        self.close_btn.setEnabled(True)
        QTimer.singleShot(250, self.check.play)

    def _on_failed(self, message: str) -> None:
        self.error_text.setText(message)
        self.stack.slide_to(self.PAGE_ERROR)
        QTimer.singleShot(250, self.cross.play)

    def _finish(self) -> None:
        if not self.uninstall_mode and self.launch_cb.isChecked() and self.exe_path:
            try:
                ops.launch(self.exe_path)
            except Exception:  # noqa: BLE001
                pass
        self._fade_out_and_quit()

    def _on_close_clicked(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel_requested = True                # распаковка остановится на ближайшем файле
            self.progress_text.setText("Отмена…")
            return
        self._fade_out_and_quit()

    # --- окно: появление, закрытие, перетаскивание ---------------------------------------
    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.setWindowOpacity(0.0)
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(380)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start()
        self._show_anim = anim

    def _fade_out_and_quit(self) -> None:
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(260)
        anim.setStartValue(self.windowOpacity())
        anim.setEndValue(0.0)
        anim.finished.connect(QApplication.quit)
        anim.start()
        self._hide_anim = anim

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and e.position().y() < 70:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e) -> None:
        if self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, _e) -> None:
        self._drag = None


def run_gui(payload: Optional[Path] = None, uninstall_dir: Optional[Path] = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    win = SetupWindow(payload, uninstall_dir)
    screen = app.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        win.move(geo.center() - win.rect().center())
    win.show()
    import os
    if "_PYI_SPLASH_IPC" in os.environ:            # заставка PyInstaller на время распаковки установщика
        try:
            import pyi_splash
            pyi_splash.close()
        except Exception:  # noqa: BLE001
            pass
    return app.exec()

