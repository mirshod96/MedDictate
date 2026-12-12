"""«Мои исправления»: врач учит программу своим частым ошибкам распознавания.

Слева — как распознаётся (например «холидох», «5 целых 2»), справа — как должно быть.
Замена срабатывает только для целых слов, без учёта регистра, во всех профилях и режимах
(Vosk, Whisper). Изменения применяются сразу, без перезапуска.
"""
from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QListWidget, QPushButton,
                             QTableWidget, QTableWidgetItem, QVBoxLayout)

from .. import APP_NAME
from ..vocabulary import load_corrections, save_corrections


class CorrectionsDialog(QDialog):
    def __init__(self, cfg, recent: list, on_saved: Optional[Callable[[], None]] = None, parent=None):
        super().__init__(parent)
        self.cfg, self.on_saved = cfg, on_saved
        self.setWindowTitle(f"{APP_NAME} — мои исправления")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.resize(620, 560)
        lay = QVBoxLayout(self)

        intro = QLabel("Если программа постоянно пишет слово неправильно — добавьте исправление: "
                       "<b>как распознаётся</b> → <b>как должно быть</b>. Работает сразу, во всех профилях.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        if recent:
            lay.addWidget(QLabel("Последние фразы (двойной щелчок — взять текст в новое исправление):"))
            self.recent = QListWidget()
            self.recent.addItems(list(reversed(recent)))
            self.recent.setMaximumHeight(120)
            self.recent.itemDoubleClicked.connect(lambda it: self._add(it.text(), ""))
            lay.addWidget(self.recent)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Как распознаётся", "Как должно быть"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        lay.addWidget(self.table, 1)
        for wrong, right in sorted(load_corrections(cfg).items()):
            self._add(wrong, right, focus=False)

        row = QHBoxLayout()
        add = QPushButton("+ Добавить")
        add.clicked.connect(lambda: self._add("", ""))
        rm = QPushButton("− Удалить выбранное")
        rm.clicked.connect(self._remove)
        row.addWidget(add)
        row.addWidget(rm)
        row.addStretch(1)
        lay.addLayout(row)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Сохранить")
        save.setDefault(True)
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        lay.addLayout(btns)

    def _add(self, wrong: str, right: str, focus: bool = True) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(wrong))
        self.table.setItem(r, 1, QTableWidgetItem(right))
        if focus:
            self.table.setCurrentCell(r, 1 if wrong else 0)
            self.table.editItem(self.table.item(r, 1 if wrong else 0))

    def _remove(self) -> None:
        for r in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(r)

    def pairs(self) -> dict:
        out = {}
        for r in range(self.table.rowCount()):
            a, b = self.table.item(r, 0), self.table.item(r, 1)
            wrong, right = (a.text().strip() if a else ""), (b.text().strip() if b else "")
            if wrong and right and wrong.lower() != right.lower():
                out[wrong] = right
        return out

    def _save(self) -> None:
        try:
            save_corrections(self.cfg, self.pairs())
        except OSError as exc:
            self.status.setText(f"<span style='color:#c62828'>Не удалось сохранить: {exc}</span>")
            return
        if self.on_saved:
            self.on_saved()
        self.accept()
