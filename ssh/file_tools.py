"""Додаткові файлові інструменти: діалог прав доступу (chmod) і пошук файлів/тексту на сервері."""
import shlex

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QCheckBox, QListWidget, QListWidgetItem, QMessageBox
)
from qfluentwidgets import BodyLabel, LineEdit, PrimaryPushButton, PushButton, SubtitleLabel

from .service_manager import CmdThread


class ChmodDialog(QDialog):
    def __init__(self, parent, name, perm_octal="0644", is_dir=False):
        super().__init__(parent)
        self.setWindowTitle(f"Права доступу — {name}")
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        lay.addWidget(SubtitleLabel(name))
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        for c, h in enumerate(["", "Читання (r)", "Запис (w)", "Виконання (x)"]):
            grid.addWidget(BodyLabel(f"<b>{h}</b>"), 0, c)
        self.boxes = []
        for r, who in enumerate(["Власник", "Група", "Інші"]):
            grid.addWidget(BodyLabel(who), r + 1, 0)
            row = []
            for c in range(3):
                cb = QCheckBox()
                cb.toggled.connect(self._from_boxes)
                grid.addWidget(cb, r + 1, c + 1)
                row.append(cb)
            self.boxes.append(row)
        lay.addLayout(grid)
        line = QHBoxLayout()
        line.addWidget(BodyLabel("Числом (octal):"))
        self.octal = LineEdit()
        self.octal.setFixedWidth(90)
        self.octal.textEdited.connect(self._from_octal)
        line.addWidget(self.octal)
        for label, val in (("755 — скрипт/папка", "755"), ("644 — файл", "644"), ("600 — лише власник", "600"), ("777", "777")):
            b = PushButton(label)
            b.clicked.connect(lambda _=False, v=val: self._set_octal(v))
            line.addWidget(b)
        line.addStretch()
        lay.addLayout(line)
        self.recursive = QCheckBox("Застосувати рекурсивно до всього вмісту")
        self.recursive.setVisible(is_dir)
        lay.addWidget(self.recursive)
        row = QHBoxLayout()
        row.addStretch()
        b_c = PushButton("Скасувати")
        b_c.clicked.connect(self.reject)
        b_o = PrimaryPushButton("Застосувати")
        b_o.clicked.connect(self.accept)
        row.addWidget(b_c)
        row.addWidget(b_o)
        lay.addLayout(row)
        self._set_octal(perm_octal[-3:])

    def _set_octal(self, text):
        self.octal.setText(text)
        self._from_octal(text)

    def _from_octal(self, text):
        t = text.strip()
        if len(t) == 3 and all(ch in "01234567" for ch in t):
            for i, ch in enumerate(t):
                v = int(ch)
                for j, bit in enumerate((4, 2, 1)):
                    self.boxes[i][j].blockSignals(True)
                    self.boxes[i][j].setChecked(bool(v & bit))
                    self.boxes[i][j].blockSignals(False)

    def _from_boxes(self):
        digits = ""
        for row in self.boxes:
            digits += str(sum(b for cb, b in zip(row, (4, 2, 1)) if cb.isChecked()))
        self.octal.setText(digits)

    def mode(self):
        t = self.octal.text().strip()
        return t if len(t) == 3 and all(ch in "01234567" for ch in t) else None


class FileSearchDialog(QDialog):
    """Пошук файлів за назвою або тексту всередині файлів у поточній папці (і глибше)."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.base = page.current_remote_dir
        self._thread = None
        self.setWindowTitle("Пошук на сервері")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        lay.addWidget(BodyLabel(f"Де шукати: <b>{self.base}</b> (разом з підпапками)"))
        row = QHBoxLayout()
        self.q = LineEdit()
        self.q.setPlaceholderText("Назва файлу (частина) або текст…")
        self.q.returnPressed.connect(self.search)
        row.addWidget(self.q, 1)
        self.chk_text = QCheckBox("шукати текст у файлах")
        row.addWidget(self.chk_text)
        self.btn = PrimaryPushButton("🔎 Шукати")
        self.btn.clicked.connect(self.search)
        row.addWidget(self.btn)
        lay.addLayout(row)
        self.status = BodyLabel("")
        self.status.setStyleSheet("color:#7d8590;")
        lay.addWidget(self.status)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self._reveal)
        lay.addWidget(self.list, 1)
        row2 = QHBoxLayout()
        b_show = PushButton("📂 Показати в списку")
        b_show.clicked.connect(lambda: self._reveal(self.list.currentItem()))
        b_open = PushButton("📝 Відкрити в редакторі")
        b_open.clicked.connect(self._open)
        b_close = PushButton("Закрити")
        b_close.clicked.connect(self.accept)
        row2.addWidget(b_show)
        row2.addWidget(b_open)
        row2.addStretch()
        row2.addWidget(b_close)
        lay.addLayout(row2)
        self.q.setFocus()

    def search(self):
        text = self.q.text().strip()
        if not text or (self._thread and self._thread.isRunning()):
            return
        base = shlex.quote(self.base)
        if self.chk_text.isChecked():
            cmd = f"grep -rIl --exclude-dir=.git --exclude-dir=node_modules -- {shlex.quote(text)} {base} 2>/dev/null | head -300"
        else:
            cmd = f"find {base} -iname {shlex.quote('*' + text + '*')} -not -path '*/.git/*' 2>/dev/null | head -300"
        self.list.clear()
        self.status.setText("⏳ Пошук…")
        self.btn.setEnabled(False)
        t = CmdThread(self.page.ssh_client, cmd, tag="search", timeout=120)
        t.done.connect(self._done)
        self._thread = t
        t.start()

    def _done(self, code, out, tag):
        self.btn.setEnabled(True)
        paths = [l for l in out.splitlines() if l.strip()]
        for p in paths:
            self.list.addItem(QListWidgetItem(p))
        self.status.setText(f"Знайдено: {len(paths)}" + (" (показано перші 300)" if len(paths) >= 300 else ""))

    def _reveal(self, item):
        if item:
            self.page.reveal_path(item.text())

    def _open(self):
        it = self.list.currentItem()
        if it:
            self.page.open_editor(it.text())
