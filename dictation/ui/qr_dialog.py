"""Окно «Подключение смартфона»: QR-код для той же Wi-Fi сети или для подключения через интернет."""
from __future__ import annotations

import threading

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QImage, QPixmap
from PyQt6.QtWidgets import QButtonGroup, QDialog, QHBoxLayout, QLabel, QPushButton, QRadioButton, QVBoxLayout

from ..mobile.mobile_mic_server import make_qr_image

HELP_LAN = (
    "1. Телефон и компьютер — в одной Wi-Fi сети (или ноутбук подключён к точке доступа телефона).\n"
    "2. Наведите камеру телефона на QR-код (или откройте адрес и введите PIN).\n"
    "3. Браузер предупредит о сертификате — это ожидаемо:\n"
    "   Safari: «Подробнее» → «посетить этот веб-сайт»;  Chrome: «Дополнительные» → «Перейти».\n"
    "4. На телефоне нажмите «Включить микрофон».")
HELP_REMOTE = (
    "Телефон может быть в любой сети: мобильный интернет, другой Wi-Fi.\n"
    "1. Дождитесь QR-кода: компьютер подключается к Cloudflare и проверяет, что адрес открывается\n"
    "   из интернета (обычно 10–40 с). Если телефон пишет «сервер не найден» — «Новый адрес».\n"
    "2. Отсканируйте его камерой телефона — предупреждений о сертификате не будет.\n"
    "3. Нажмите «Включить микрофон».\n"
    "🔒 Звук и текст шифруются на телефоне ключом из QR-кода: Cloudflare и интернет-провайдер "
    "видят только зашифрованные данные. Через интернет вход только по QR (PIN отключён).")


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
        self.setMinimumWidth(520)

        self.lan_rb = QRadioButton("📶 Та же Wi-Fi сеть")
        self.remote_rb = QRadioButton("🌐 Через интернет (телефон в другой сети)")
        self.mode = QButtonGroup(self)
        self.mode.addButton(self.lan_rb, 0)
        self.mode.addButton(self.remote_rb, 1)
        (self.remote_rb if server.remote_enabled else self.lan_rb).setChecked(True)
        self.mode.idToggled.connect(self._on_mode)
        modes = QHBoxLayout()
        modes.addWidget(self.lan_rb)
        modes.addWidget(self.remote_rb)

        self.qr_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.qr_lbl.setMinimumSize(260, 260)
        self.url_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.url_lbl.setWordWrap(True)
        self.pin_title = QLabel("PIN для ручного ввода:", alignment=Qt.AlignmentFlag.AlignCenter)
        self.pin_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        font = QFont()
        font.setPointSize(26)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 6)
        self.pin_lbl.setFont(font)
        self.phone_lbl = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.help_lbl = QLabel()
        self.help_lbl.setWordWrap(True)
        self.fp_lbl = QLabel(f"SHA-256 сертификата: {server.fingerprint[:47]}…")
        self.fp_lbl.setToolTip(server.fingerprint)
        self.fp_lbl.setStyleSheet("color: gray; font-size: 10px;")

        new_btn = QPushButton("Новый код")
        new_btn.clicked.connect(lambda: server.rotate_pairing())
        self.new_addr_btn = QPushButton("Новый адрес")
        self.new_addr_btn.setToolTip("Перезапустить туннель с новым адресом — если телефон пишет "
                                     "«сервер не найден»")
        self.new_addr_btn.clicked.connect(
            lambda: threading.Thread(target=self.server.restart_remote, daemon=True).start())
        revoke_btn = QPushButton("Отключить все телефоны")
        revoke_btn.clicked.connect(lambda: server.revoke_all())
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.hide)
        buttons = QHBoxLayout()
        for b in (new_btn, self.new_addr_btn, revoke_btn, close_btn):
            buttons.addWidget(b)

        lay = QVBoxLayout(self)
        lay.addLayout(modes)
        lay.addWidget(self.qr_lbl)
        lay.addWidget(self.url_lbl)
        lay.addWidget(self.pin_title)
        lay.addWidget(self.pin_lbl)
        lay.addWidget(self.phone_lbl)
        lay.addWidget(self.help_lbl)
        lay.addWidget(self.fp_lbl)
        lay.addLayout(buttons)

        bridge.pairing_changed.connect(self.refresh)
        bridge.phone_changed.connect(self._on_phone)
        self._on_phone(server.phone_connected, "")
        self.refresh()

    def _remote(self) -> bool:
        return self.remote_rb.isChecked()

    def _on_mode(self, _id: int, checked: bool) -> None:
        if not checked:
            return
        if self._remote():
            # первый запуск может скачивать cloudflared — не блокируем окно
            threading.Thread(target=self.server.start_remote, daemon=True).start()
        else:
            threading.Thread(target=self.server.stop_remote, daemon=True).start()
        self.refresh()

    def refresh(self) -> None:
        remote = self._remote()
        self.new_addr_btn.setVisible(remote)
        self.help_lbl.setText(HELP_REMOTE if remote else HELP_LAN)
        self.pin_title.setVisible(not remote)
        self.pin_lbl.setVisible(not remote)
        self.fp_lbl.setVisible(not remote)
        if self.server.failed:
            self.url_lbl.setText("⚠ Сервер не запущен — порт занят? Подробности в логе")
            self.qr_lbl.clear()
            return
        url = self.server.pairing_url_for(remote)
        if url is None:
            self.qr_lbl.clear()
            self.qr_lbl.setText("⏳")
            self.url_lbl.setText(f"Подключение через интернет: {self.server.tunnel_status}")
            return
        self.qr_lbl.setPixmap(qr_pixmap(url))
        self.url_lbl.setText((self.server.tunnel_url + "  🔒") if remote else self.server.origin)
        self.pin_lbl.setText(self.server.pin)

    def _on_phone(self, connected: bool, info: str) -> None:
        self.phone_lbl.setText(f"✅ Смартфон подключён {info}" if connected else "Смартфон не подключён")
