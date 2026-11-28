"""Вкладка «Калькулятори»: список ліворуч, поля і результат праворуч (перерахунок під час введення)."""
from core.i18n import _T, _TF
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QListWidget, QSplitter,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import ComboBox, LineEdit

from core.ui import copy_text, kind_color, mono_font
from .calcs import CALCS


class CalcTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        sp = QSplitter(Qt.Orientation.Horizontal)
        self.list = QListWidget()
        for c in CALCS:
            self.list.addItem(c["name"])
        self.list.currentRowChanged.connect(self._select)
        sp.addWidget(self.list)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        self.title = QLabel("")
        self.title.setStyleSheet("font-weight: 700; font-size: 15px;")
        rl.addWidget(self.title)
        self.form_box = QWidget()
        self.form = QFormLayout(self.form_box)
        self.form.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.form_box)
        hint = QLabel(_T("Можна писати з префіксами: 4.7k, 4k7, 100n, 16M, 2.2u. Подвійний клік по результату — копіювати."))
        hint.setStyleSheet("color: gray; font-size: 11px;")
        rl.addWidget(hint)
        self.out = QTableWidget(0, 2)
        self.out.setHorizontalHeaderLabels([_T("Величина"), _T("Результат")])
        self.out.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.out.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.out.verticalHeader().setVisible(False)
        self.out.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.out.setFont(mono_font(11))
        self.out.cellDoubleClicked.connect(lambda r, c: copy_text(self.out.item(r, 1).text()))
        rl.addWidget(self.out, 1)
        self.swatch = QLabel("")
        self.swatch.setTextFormat(Qt.TextFormat.RichText)
        rl.addWidget(self.swatch)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: gray;")
        rl.addWidget(self.note)
        sp.addWidget(right)
        sp.setSizes([280, 800])
        lay.addWidget(sp)
        self.widgets = {}
        self.values = {}
        self.list.setCurrentRow(0)

    def _select(self, row):
        if row < 0:
            return
        c = CALCS[row]
        self.cur = c
        self.title.setText(c["name"])
        while self.form.rowCount():
            self.form.removeRow(0)
        self.widgets = {}
        store = self.values.setdefault(c["key"], {})
        for inp in c["inputs"]:
            key, label, default, unit = inp[:4]
            if len(inp) > 4:
                w = ComboBox()
                for val, text in inp[4]:
                    w.addItem(text, userData=val)
                i = next((k for k, (val, _) in enumerate(inp[4]) if val == store.get(key, default)), 0)
                w.setCurrentIndex(i)
                w.currentIndexChanged.connect(self._calc)
            else:
                w = LineEdit()
                w.setText(store.get(key, default))
                w.textChanged.connect(self._calc)
            self.widgets[key] = w
            self.form.addRow(f"{label}" + (f", {unit}" if unit else "") + ":", w)
        self._calc()

    def _vals(self):
        out = {}
        for k, w in self.widgets.items():
            out[k] = w.currentData() if isinstance(w, ComboBox) else w.text()
        self.values[self.cur["key"]] = dict(out)
        return out

    def _calc(self, *_):
        try:
            rows, note = self.cur["fn"](self._vals())
        except (TypeError, ValueError, ZeroDivisionError, OverflowError) as e:
            rows, note = [(_T("Помилка"), _TF('перевірте значення ({0})', type(e).__name__), "err")], ""
        self.out.setRowCount(len(rows))
        sw = []
        for i, r in enumerate(rows):
            lvl = r[2] if len(r) > 2 else ""
            a = QTableWidgetItem(r[0])
            b = QTableWidgetItem(str(r[1]))
            if lvl.startswith("colors:"):
                cols = lvl[7:].split(",")
                sw.append(f"<b>{r[0]}:</b> " + "".join(
                    f'<span style="background:{c}; color:{c};">&nbsp;&nbsp;&nbsp;&nbsp;</span>&nbsp;' for c in cols))
            elif lvl:
                col = kind_color(lvl)
                if col:
                    b.setForeground(QColor(col))
            self.out.setItem(i, 0, a)
            self.out.setItem(i, 1, b)
        self.swatch.setText("&nbsp;&nbsp;&nbsp;".join(sw))
        self.swatch.setVisible(bool(sw))
        self.note.setText(note or "")
