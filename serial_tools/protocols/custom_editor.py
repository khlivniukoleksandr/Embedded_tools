"""Редактор власних протоколів: опис формату + перевірка на вставлених байтах."""
from core.i18n import _T, _TF
import copy
import json

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                             QGroupBox, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                             QPlainTextEdit, QSpinBox, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
                             QVBoxLayout, QWidget)
from qfluentwidgets import ComboBox, LineEdit, PushButton

from core.app_settings import settings
from core.ui import mono_font
from .custom import FIELD_TYPES, NO_CRC, checksum_names, new_spec, test_parse

COLS = [_T("Назва"), _T("Тип"), _T("Зсув"), _T("N / біт"), _T("Масштаб"), _T("+ Зсув"), _T("Од."), _T("Для типу"), _T("Порядок")]
EXAMPLES = {
    "binary": _T("AA 55 04 01 85 FF E4 0C xx xx   ← вставте один або кілька кадрів у HEX (CRC можна взяти з реального потоку)"),
    "text": "T=21.5;H=40",
}


def _spin(lo, hi, val):
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(int(val))
    return s


class CustomProtocolsDialog(QDialog):
    def __init__(self, parent=None, current=None):
        super().__init__(parent)
        self.setWindowTitle(_T("🛠 Власні протоколи"))
        self.resize(1250, 820)
        self.specs = copy.deepcopy(settings.get("serial_custom_protocols") or [])
        self.chosen = None
        self._cur = -1
        root = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        for title, fn in ((_T("➕ Новий"), self._new), (_T("⧉ Дублювати"), self._dup), (_T("🗑 Видалити"), self._del),
                          (_T("📥 Імпорт JSON…"), self._import), (_T("📤 Експорт JSON…"), self._export)):
            b = PushButton(title)
            b.clicked.connect(fn)
            left.addWidget(b)
        lw = QWidget()
        lw.setLayout(left)
        lw.setFixedWidth(230)
        root.addWidget(lw)

        self.form = QWidget()
        fl = QVBoxLayout(self.form)
        fl.setContentsMargins(0, 0, 0, 0)
        top = QFormLayout()
        self.e_name = LineEdit()
        top.addRow(_T("Назва:"), self.e_name)
        row = QHBoxLayout()
        self.e_kind = ComboBox()
        self.e_kind.addItem(_T("Бінарний кадр"), userData="binary")
        self.e_kind.addItem(_T("Текстовий рядок (регулярний вираз)"), userData="text")
        self.e_kind.currentIndexChanged.connect(self._kind_changed)
        row.addWidget(self.e_kind)
        row.addWidget(QLabel(_T("Швидкість порту:")))
        self.e_baud = LineEdit()
        self.e_baud.setFixedWidth(110)
        row.addWidget(self.e_baud)
        row.addStretch(1)
        top.addRow(_T("Формат:"), row)
        self.e_notes = LineEdit()
        self.e_notes.setPlaceholderText(_T("підказка, що показуватиметься над панеллю"))
        top.addRow(_T("Опис:"), self.e_notes)
        fl.addLayout(top)

        self.kstack = QStackedWidget()
        # --- бінарний ---
        bw = QWidget()
        bl = QHBoxLayout(bw)
        bl.setContentsMargins(0, 0, 0, 0)
        g1 = QGroupBox(_T("Кадр"))
        f1 = QFormLayout(g1)
        self.e_sync = LineEdit()
        self.e_sync.setPlaceholderText(_T("AA 55 (порожньо — без sync)"))
        f1.addRow("Sync (HEX):", self.e_sync)
        self.e_endian = QComboBox()
        self.e_endian.addItem("Little-endian (STM32, ESP, x86)", "<")
        self.e_endian.addItem(_T("Big-endian (мережевий)"), ">")
        f1.addRow(_T("Порядок байтів:"), self.e_endian)
        self.e_lenmode = QComboBox()
        self.e_lenmode.addItem(_T("Із поля довжини"), "field")
        self.e_lenmode.addItem(_T("Фіксована"), "fixed")
        f1.addRow(_T("Довжина:"), self.e_lenmode)
        self.e_fixed = _spin(1, 4096, 16)
        f1.addRow(_T("   фіксована, байт:"), self.e_fixed)
        lr = QHBoxLayout()
        self.e_loff = _spin(0, 255, 2)
        self.e_lsize = _spin(1, 4, 1)
        self.e_ladd = _spin(-255, 255, 0)
        for t, w in ((_T("зсув"), self.e_loff), (_T("розмір"), self.e_lsize), (_T("загальна = поле +"), self.e_ladd)):
            lr.addWidget(QLabel(t))
            lr.addWidget(w)
        f1.addRow(_T("   поле довжини:"), lr)
        self.e_max = _spin(4, 65535, 512)
        f1.addRow(_T("   максимум (захист):"), self.e_max)
        bl.addWidget(g1, 1)
        g2 = QGroupBox(_T("Тип повідомлення і контрольна сума"))
        f2 = QFormLayout(g2)
        tr = QHBoxLayout()
        self.e_toff = _spin(0, 255, 3)
        self.e_tsize = _spin(0, 4, 1)
        tr.addWidget(QLabel(_T("зсув")))
        tr.addWidget(self.e_toff)
        tr.addWidget(QLabel(_T("розмір (0 — немає)")))
        tr.addWidget(self.e_tsize)
        f2.addRow(_T("Поле типу:"), tr)
        self.e_tnames = QPlainTextEdit()
        self.e_tnames.setPlaceholderText("1=TELEMETRY\n2=STATUS\n0x10=GPS")
        self.e_tnames.setMaximumHeight(70)
        f2.addRow(_T("Назви типів:"), self.e_tnames)
        self.e_crc = ComboBox()
        self.e_crc.addItems(checksum_names())
        self.e_crc.setMaxVisibleItems(18)
        f2.addRow(_T("Контрольна сума:"), self.e_crc)
        cr = QHBoxLayout()
        self.e_cfrom = _spin(0, 255, 0)
        cr.addWidget(QLabel(_T("рахувати з байта")))
        cr.addWidget(self.e_cfrom)
        cr.addWidget(QLabel(_T("до CRC; у кадрі:")))
        self.e_cend = QComboBox()
        self.e_cend.addItem("LE", "<")
        self.e_cend.addItem("BE", ">")
        cr.addWidget(self.e_cend)
        cr.addStretch(1)
        f2.addRow("", cr)
        bl.addWidget(g2, 1)
        self.kstack.addWidget(bw)
        # --- текст ---
        tw = QWidget()
        tl = QFormLayout(tw)
        self.e_regex = LineEdit()
        self.e_regex.setPlaceholderText(r"T=(?P<temp>[-\d.]+);H=(?P<hum>[\d.]+)")
        self.e_regex.setFont(mono_font(10))
        tl.addRow(_T("Регулярний вираз:"), self.e_regex)
        self.e_ttype = LineEdit()
        self.e_ttype.setPlaceholderText("LINE")
        tl.addRow(_T("Назва повідомлення:"), self.e_ttype)
        tl.addRow("", QLabel(_T("Кожна іменована група (?P<назва>…) стає полем. У таблиці нижче можна задати масштаб "
                             "і одиниці для полів з тими ж назвами (тип/зсув ігноруються).")))
        self.kstack.addWidget(tw)
        fl.addWidget(self.kstack)

        fb = QHBoxLayout()
        fb.addWidget(QLabel(_T("<b>Поля</b>  (зсув від початку кадру, від'ємний — від кінця; N — довжина для char/bytes "
                            "або номер біта для bits)")))
        fb.addStretch(1)
        for t, fn in ((_T("➕ Поле"), self._add_field), ("➖", self._del_field)):
            b = PushButton(t)
            b.clicked.connect(fn)
            fb.addWidget(b)
        fl.addLayout(fb)
        self.ft = QTableWidget(0, len(COLS))
        self.ft.setHorizontalHeaderLabels(COLS)
        self.ft.verticalHeader().setVisible(False)
        self.ft.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.ft.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        fl.addWidget(self.ft, 2)

        tg = QGroupBox(_T("Перевірка на прикладі"))
        tgl = QVBoxLayout(tg)
        self.sample = QPlainTextEdit()
        self.sample.setFont(mono_font(9.5))
        self.sample.setMaximumHeight(70)
        tgl.addWidget(self.sample)
        tb = QHBoxLayout()
        b = PushButton(_T("▶ Розібрати"))
        b.clicked.connect(self._test)
        tb.addWidget(b)
        self.test_out = QLabel("")
        self.test_out.setWordWrap(True)
        self.test_out.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.test_out.setFont(mono_font(9))
        tb.addWidget(self.test_out, 1)
        tgl.addLayout(tb)
        fl.addWidget(tg, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Save).setText(_T("Зберегти й використати"))
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        fl.addWidget(bb)
        root.addWidget(self.form, 1)

        for sp in self.specs:
            self.list.addItem(sp["name"])
        if not self.specs:
            self._new()
        else:
            i = next((k for k, sp in enumerate(self.specs) if sp["id"] == current), 0)
            self.list.setCurrentRow(i)

    # ------------------------------ список ------------------------------
    def _select(self, row):
        if self._cur >= 0 and self._cur < len(self.specs):
            self.specs[self._cur] = self._collect(self.specs[self._cur])
            self.list.item(self._cur).setText(self.specs[self._cur]["name"])
        self._cur = row
        if 0 <= row < len(self.specs):
            self._load(self.specs[row])
        self.form.setEnabled(0 <= row < len(self.specs))

    def _new(self):
        sp = new_spec(_TF('Протокол {0}', len(self.specs) + 1))
        self.specs.append(sp)
        self.list.addItem(sp["name"])
        self.list.setCurrentRow(len(self.specs) - 1)

    def _dup(self):
        if self._cur < 0:
            return
        sp = copy.deepcopy(self._collect(self.specs[self._cur]))
        import uuid
        sp["id"] = uuid.uuid4().hex[:10]
        sp["name"] += _T(" (копія)")
        self.specs.append(sp)
        self.list.addItem(sp["name"])
        self.list.setCurrentRow(len(self.specs) - 1)

    def _del(self):
        r = self._cur
        if r < 0:
            return
        if QMessageBox.question(self, _T("Видалити"), _TF('Видалити «{0}»?', self.specs[r]['name'])) != QMessageBox.StandardButton.Yes:
            return
        self._cur = -1
        self.specs.pop(r)
        self.list.takeItem(r)
        if self.specs:
            self.list.setCurrentRow(min(r, len(self.specs) - 1))
        else:
            self.form.setEnabled(False)

    def _import(self):
        p, _ = QFileDialog.getOpenFileName(self, _T("Опис протоколу"), "", "JSON (*.json)")
        if not p:
            return
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            items = data if isinstance(data, list) else [data]
            import uuid
            for sp in items:
                base = new_spec()
                base.update(sp)
                base["id"] = uuid.uuid4().hex[:10]
                self.specs.append(base)
                self.list.addItem(base["name"])
            self.list.setCurrentRow(len(self.specs) - 1)
        except Exception as e:
            QMessageBox.warning(self, _T("Імпорт"), _TF('Не вдалося прочитати: {0}', e))

    def _export(self):
        if self._cur < 0:
            return
        sp = self._collect(self.specs[self._cur])
        p, _ = QFileDialog.getSaveFileName(self, _T("Експорт"), f"{sp['name']}.json", "JSON (*.json)")
        if p:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(sp, f, ensure_ascii=False, indent=1)

    # ------------------------------ форма ------------------------------
    def _kind_changed(self, *_):
        text = self.e_kind.currentData() == "text"
        self.kstack.setCurrentIndex(1 if text else 0)
        self.sample.setPlaceholderText(EXAMPLES["text" if text else "binary"])

    def _load(self, sp):
        self.e_name.setText(sp["name"])
        self.e_kind.setCurrentIndex(1 if sp.get("kind") == "text" else 0)
        self._kind_changed()
        self.e_baud.setText(str(sp.get("baud", 115200)))
        self.e_notes.setText(sp.get("notes", ""))
        self.e_sync.setText(sp.get("sync", ""))
        self.e_endian.setCurrentIndex(0 if sp.get("endian", "<") == "<" else 1)
        self.e_lenmode.setCurrentIndex(0 if sp.get("len_mode") != "fixed" else 1)
        self.e_fixed.setValue(int(sp.get("fixed_len", 16)))
        self.e_loff.setValue(int(sp.get("len_off", 2)))
        self.e_lsize.setValue(int(sp.get("len_size", 1)))
        self.e_ladd.setValue(int(sp.get("len_add", 0)))
        self.e_max.setValue(int(sp.get("max_len", 512)))
        self.e_toff.setValue(int(sp.get("type_off", 0)))
        self.e_tsize.setValue(int(sp.get("type_size", 0)))
        self.e_tnames.setPlainText(sp.get("type_names", ""))
        self.e_crc.setCurrentText(_T("немає") if (sp.get("crc") or "") in NO_CRC else sp["crc"])
        self.e_cfrom.setValue(int(sp.get("crc_from", 0)))
        self.e_cend.setCurrentIndex(0 if sp.get("crc_endian", "<") == "<" else 1)
        self.e_regex.setText(sp.get("regex", ""))
        self.e_ttype.setText(sp.get("text_type", ""))
        self.ft.setRowCount(0)
        for f in sp.get("fields", []):
            self._add_field(f)
        self.sample.setPlainText(sp.get("sample", ""))

    def _add_field(self, f=None):
        f = f if isinstance(f, dict) else {"name": f"field{self.ft.rowCount() + 1}", "type": "u8",
                                           "off": 0, "scale": 1, "add": 0, "unit": "", "for": "", "n": 0}
        r = self.ft.rowCount()
        self.ft.insertRow(r)
        vals = [f.get("name", ""), None, f.get("off", 0), f.get("n", 0), f.get("scale", 1), f.get("add", 0),
                f.get("unit", ""), f.get("for", ""), None]
        for c, v in enumerate(vals):
            if c == 1:
                cb = QComboBox()
                cb.addItems(list(FIELD_TYPES))
                cb.setCurrentText(f.get("type", "u8"))
                self.ft.setCellWidget(r, c, cb)
            elif c == 8:
                cb = QComboBox()
                cb.addItem(_T("як кадр"), "")
                cb.addItem("LE", "<")
                cb.addItem("BE", ">")
                cb.setCurrentIndex({"": 0, "<": 1, ">": 2}.get(f.get("endian", ""), 0))
                self.ft.setCellWidget(r, c, cb)
            else:
                self.ft.setItem(r, c, QTableWidgetItem(str(v)))

    def _del_field(self):
        rows = sorted({i.row() for i in self.ft.selectedIndexes()}, reverse=True)
        for r in rows or [self.ft.rowCount() - 1]:
            if r >= 0:
                self.ft.removeRow(r)

    def _collect(self, base):
        sp = dict(base)

        def num(t, d=0, f=float):
            try:
                return f(t)
            except (TypeError, ValueError):
                return d
        sp.update({
            "name": self.e_name.text().strip() or _T("Без назви"), "kind": self.e_kind.currentData(),
            "baud": num(self.e_baud.text(), 115200, int), "notes": self.e_notes.text().strip(),
            "sync": self.e_sync.text().strip(), "endian": self.e_endian.currentData(),
            "len_mode": self.e_lenmode.currentData(), "fixed_len": self.e_fixed.value(), "len_off": self.e_loff.value(),
            "len_size": self.e_lsize.value(), "len_add": self.e_ladd.value(), "max_len": self.e_max.value(),
            "type_off": self.e_toff.value(), "type_size": self.e_tsize.value(),
            "type_names": self.e_tnames.toPlainText(), "crc": self.e_crc.currentText(),
            "crc_from": self.e_cfrom.value(), "crc_endian": self.e_cend.currentData(),
            "regex": self.e_regex.text(), "text_type": self.e_ttype.text().strip(),
            "sample": self.sample.toPlainText(),
        })
        fields = []
        for r in range(self.ft.rowCount()):
            t = lambda c: (self.ft.item(r, c).text().strip() if self.ft.item(r, c) else "")
            if not t(0):
                continue
            fields.append({"name": t(0), "type": self.ft.cellWidget(r, 1).currentText(), "off": num(t(2), 0, int),
                           "n": num(t(3), 0, int), "scale": num(t(4), 1), "add": num(t(5), 0), "unit": t(6),
                           "for": t(7), "endian": self.ft.cellWidget(r, 8).currentData()})
        sp["fields"] = fields
        return sp

    def _test(self):
        if self._cur < 0:
            return
        sp = self._collect(self.specs[self._cur])
        try:
            msgs, d = test_parse(sp, self.sample.toPlainText())
        except Exception as e:
            self.test_out.setText(f"⚠ {type(e).__name__}: {e}")
            return
        lines = [f"✓ {m.type}: {m.summary}" for m in msgs[:12]]
        lines.append(_TF('кадрів {0}, помилок CRC {1}, пропущено байт {2}', d.ok, d.bad, d.skipped)
                     + (_TF(', у буфері чекає {0} Б (неповний кадр?)', len(d.buf)) if d.buf else ""))
        if not msgs and d.bad:
            lines.append(_T("💡 Кадр знайдено, але CRC не збігся — перевірте алгоритм, діапазон «з байта» і порядок байтів CRC."))
        self.test_out.setText("\n".join(lines))

    def _accept(self):
        if 0 <= self._cur < len(self.specs):
            self.specs[self._cur] = self._collect(self.specs[self._cur])
            self.chosen = self.specs[self._cur]["id"]
        settings.put(serial_custom_protocols=self.specs)
        self.accept()
