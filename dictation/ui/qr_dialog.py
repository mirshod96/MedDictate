"""Окно «Подключение смартфона»: QR-код, PIN, отпечаток сертификата, состояние телефона."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QImage, QPixmap
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..mobile.mobile_mic_server import make_qr_image


def qr_pixmap(text: str, box_size: int = 7) -> QPixmap:
    img = make_qr_image(text, box_size=box_size)
    data = img.tobytes("raw", "RGB")
    qimg = QImage(data, img.width, img.height, img.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())   # copy(): QImage не должен ссылаться на временный буфер


class PairingDialog(QDialog):
    def __init__(self, server, bridge, parent=None):
        super().__init__(parent)
        self.server = server
        self.setWindowTitle("Подключение смартфона — MedDictate")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self.qr_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.url_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.pin_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        font = QFont()
        font.setPointSize(26)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 6)
        self.pin_lbl.setFont(font)
        self.phone_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)

        help_lbl = QLabel(
            "1. Подключите смартфон к той же Wi-Fi сети, что и этот компьютер.\n"
            "2. Наведите камеру на QR-код (или откройте адрес и введите PIN).\n"
            "3. Браузер предупредит о самоподписанном сертификате — это ожидаемо:\n"
            "   Safari: «Подробнее» → «посетить этот веб-сайт»;  Chrome: «Дополнительные» → «Перейти».\n"
            "   Отпечаток сертификата (SHA-256) можно сверить ниже.\n"
            "4. На телефоне нажмите «Включить микрофон».\n"
            "QR-код и PIN одноразовые: после подключения они обновляются.")
        help_lbl.setWordWrap(True)
        fp_lbl = QLabel(f"SHA-256: {server.fingerprint[:47]}…")
        fp_lbl.setToolTip(server.fingerprint)
        fp_lbl.setStyleSheet("color: gray; font-size: 10px;")
        fp_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        new_btn = QPushButton("Новый код")
        new_btn.clicked.connect(lambda: server.rotate_pairing())
        revoke_btn = QPushButton("Отключить все телефоны")
        revoke_btn.clicked.connect(lambda: server.revoke_all())
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.hide)
        buttons = QHBoxLayout()
        for b in (new_btn, revoke_btn, close_btn):
            buttons.addWidget(b)

        lay = QVBoxLayout(self)
        lay.addWidget(self.qr_lbl)
        lay.addWidget(self.url_lbl)
        lay.addWidget(QLabel("PIN для ручного ввода:", alignment=Qt.AlignmentFlag.AlignCenter))
        lay.addWidget(self.pin_lbl)
        lay.addWidget(self.phone_lbl)
        lay.addWidget(help_lbl)
        lay.addWidget(fp_lbl)
        lay.addLayout(buttons)

        bridge.pairing_changed.connect(self.refresh)
        bridge.phone_changed.connect(self._on_phone)
        self._on_phone(server.phone_connected, "")
        self.refresh()

    def refresh(self) -> None:
        if self.server.failed:
            self.url_lbl.setText("⚠ Сервер не запущен — порт занят? Подробности в logs/app.log")
        else:
            self.url_lbl.setText(self.server.origin)
        self.qr_lbl.setPixmap(qr_pixmap(self.server.pairing_url))
        self.pin_lbl.setText(self.server.pin)

    def _on_phone(self, connected: bool, info: str) -> None:
        self.phone_lbl.setText(f"✅ Смартфон подключён {info}" if connected else "Смартфон не подключён")
