"""Вкладки інструментів: C-структури, кодування кадрів, regex/printf, генератор таблиць."""
from core.i18n import _T, _TF
import re

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
                             QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import CheckBox, ComboBox, LineEdit, PrimaryPushButton, PushButton, SpinBox

from core.ui import copy_text, field, kind_color, mono_font, parse_hex_bytes
from . import coding


def _table(cols, stretch=-1):
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.verticalHeader().setVisible(False)
    t.setFont(mono_font(10))
    for i in range(len(cols)):
        t.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(stretch if stretch >= 0 else len(cols) - 1, QHeaderView.ResizeMode.Stretch)
    return t


def _status(lbl, text, kind="dim"):
    lbl.setText(text)
    col = kind_color(kind)
    lbl.setStyleSheet(f"color: {col};" if col else "color: gray;")


def _input_bytes(text, mode):
    if mode == "hex":
        return parse_hex_bytes(text)
    from core.ui import escape_text_to_bytes
    return escape_text_to_bytes(text) if mode == "text" else text.encode()


# ============================== C-структури ==============================
class StructTab(QWidget):
    EXAMPLE = """typedef struct __attribute__((packed)) {
    uint8_t  sync;        // 0xA5
    uint16_t id;
    float    temp;
    int16_t  accel[3];
    char     name[8];
    uint32_t crc;
} packet_t;"""

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        sp = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel(_T("Опис структури (C):")))
        self.src = QPlainTextEdit()
        self.src.setFont(mono_font(10))
        self.src.setPlainText(self.EXAMPLE)
        self.src.textChanged.connect(self._parse)
        ll.addWidget(self.src, 1)
        r = QHBoxLayout()
        self.packed = CheckBox(_T("packed (без вирівнювання)"))
        self.packed.setChecked(True)
        self.packed.toggled.connect(self._parse)
        r.addWidget(self.packed)
        self.endian = ComboBox()
        self.endian.addItem("Little-endian", userData="<")
        self.endian.addItem("Big-endian", userData=">")
        self.endian.currentIndexChanged.connect(self._parse)
        r.addWidget(self.endian)
        ll.addLayout(r)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ll.addWidget(self.info)
        sp.addWidget(left)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        self.hex = LineEdit()
        self.hex.setFont(mono_font(10))
        self.hex.setPlaceholderText(_T("HEX-байти пакета, напр. A5 01 00 00 00 C8 41 …"))
        self.hex.textChanged.connect(self._decode)
        rl.addLayout(field(_T("Байти → поля"), self.hex))
        self.table = _table([_T("Поле"), _T("Тип"), _T("Зсув"), _T("Байти"), _T("Значення")])
        self.table.itemChanged.connect(self._edited)
        rl.addWidget(self.table, 1)
        r = QHBoxLayout()
        b = PrimaryPushButton(_T("⬆ Поля → байти"))
        b.setToolTip(_T("Відредагуйте колонку «Значення» (масив — через кому) і зберіть пакет"))
        b.clicked.connect(self._encode)
        r.addWidget(b)
        b = PushButton("📋 Python struct")
        b.clicked.connect(lambda: copy_text(self._pyfmt))
        r.addWidget(b)
        r.addStretch(1)
        rl.addLayout(r)
        self.status = QLabel("")
        rl.addWidget(self.status)
        sp.addWidget(right)
        sp.setSizes([420, 700])
        lay.addWidget(sp)
        self.fields = []
        self._pyfmt = ""
        self._filling = False
        self._parse()

    def _parse(self, *_):
        try:
            self.fields = coding.parse_struct(self.src.toPlainText())
            rows, total, fmt = coding.layout(self.fields, self.packed.isChecked(), self.endian.currentData())
            self._pyfmt = _TF("struct.unpack('{0}', data)  # {1} байт", fmt, total)
            self.info.setText(_TF('Розмір: <b>{0} байт</b> · полів {1} · Python: <code>{2}</code>', total, len(self.fields), fmt))
            self._filling = True
            self.table.setRowCount(len(rows))
            for i, (name, ctype, cnt, off, size) in enumerate(rows):
                for c, v in enumerate((name, f"{ctype}[{cnt}]" if cnt > 1 else ctype, str(off), "", "0" if cnt == 1 else ", ".join(["0"] * cnt))):
                    it = QTableWidgetItem(v)
                    if c != 4:
                        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(i, c, it)
            self._filling = False
            self._decode()
        except ValueError as e:
            self.fields = []
            _status(self.info, f"⚠ {e}", "err")

    def _decode(self, *_):
        if not self.fields or not self.hex.text().strip():
            return
        try:
            data = parse_hex_bytes(self.hex.text())
            vals, total = coding.unpack(self.fields, data, self.packed.isChecked(), self.endian.currentData())
        except ValueError as e:
            _status(self.status, f"⚠ {e}", "err")
            return
        self._filling = True
        for i, (name, ctype, cnt, off, hx, v) in enumerate(vals):
            self.table.item(i, 3).setText(hx)
            txt = ", ".join(f"{x:g}" if isinstance(x, float) else str(x) for x in v) if isinstance(v, list) else \
                (f"{v:g}" if isinstance(v, float) else str(v))
            if isinstance(v, int) and not isinstance(v, bool):
                txt += f"  (0x{v & 0xFFFFFFFFFFFFFFFF:X})" if v >= 0 else ""
            self.table.item(i, 4).setText(txt)
        self._filling = False
        extra = len(data) - total
        _status(self.status, _TF('✓ Розібрано {0} байт', total) + (_TF(', зайвих {0}', extra) if extra > 0 else ""), "ok")

    def _edited(self, it):
        if not self._filling and it.column() == 4:
            self._encode()

    def _encode(self):
        if not self.fields:
            return
        vals = {}
        for i, (name, _, _) in enumerate(self.fields):
            vals[name] = re.sub(r"\s*\(0x[0-9A-Fa-f]+\)$", "", self.table.item(i, 4).text())
        try:
            data = coding.pack(self.fields, vals, self.packed.isChecked(), self.endian.currentData())
        except (ValueError, OverflowError, Exception) as e:
            _status(self.status, f"⚠ {e}", "err")
            return
        self.hex.blockSignals(True)
        self.hex.setText(data.hex(" ").upper())
        self.hex.blockSignals(False)
        self._decode()


# ============================== кодування кадрів ==============================
class CodecTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.codec = ComboBox()
        for key, name, *_ in coding.CODECS:
            self.codec.addItem(name, userData=key)
        self.codec.addItem(_T("XOR з ключем"), userData="xor")
        r.addLayout(field(_T("Перетворення"), self.codec), 2)
        self.mode = ComboBox()
        self.mode.addItem("HEX", userData="hex")
        self.mode.addItem(_T("Текст (з \\n \\xNN)"), userData="text")
        r.addLayout(field(_T("Вхід як"), self.mode))
        self.key = LineEdit()
        self.key.setPlaceholderText(_T("ключ XOR (HEX), напр. 5A"))
        r.addLayout(field(_T("Ключ"), self.key))
        lay.addLayout(r)
        self.inp = QPlainTextEdit()
        self.inp.setFont(mono_font(10))
        self.inp.setPlaceholderText(_T("Вхідні дані"))
        self.inp.setPlainText("11 22 00 33 C0 7E")
        lay.addWidget(self.inp, 1)
        r = QHBoxLayout()
        b = PrimaryPushButton(_T("⬇ Кодувати"))
        b.clicked.connect(lambda: self._run(True))
        r.addWidget(b)
        b = PushButton(_T("⬆ Декодувати"))
        b.clicked.connect(lambda: self._run(False))
        r.addWidget(b)
        b = PushButton(_T("⇅ Результат → вхід"))
        b.clicked.connect(self._swap)
        r.addWidget(b)
        b = PushButton(_T("📋 Копіювати"))
        b.clicked.connect(lambda: copy_text(self.out.toPlainText()))
        r.addWidget(b)
        r.addStretch(1)
        self.status = QLabel("")
        r.addWidget(self.status)
        lay.addLayout(r)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(mono_font(10))
        lay.addWidget(self.out, 1)
        self._last_hex = ""

    def _run(self, enc):
        key = self.codec.currentData()
        txt = self.inp.toPlainText()
        try:
            if key == "xor":
                data = _input_bytes(txt, self.mode.currentData())
                res = coding.xor_key(data, parse_hex_bytes(self.key.text() or "00"))
            else:
                c = next(c for c in coding.CODECS if c[0] == key)
                _, name, fe, fd, text_in = c
                if enc:
                    res = fe(_input_bytes(txt, self.mode.currentData()))
                else:
                    if not fd:
                        raise ValueError(_T("Для цього перетворення є лише кодування"))
                    res = fd(txt if text_in else _input_bytes(txt, self.mode.currentData()))
        except Exception as e:
            _status(self.status, f"⚠ {e}", "err")
            return
        if isinstance(res, str):
            self.out.setPlainText(res)
            self._last_hex = ""
            _status(self.status, _TF('✓ {0} символів', len(res)), "ok")
            return
        self._last_hex = res.hex(" ").upper()
        text = res.decode("utf-8", "replace") if all(32 <= b < 127 or b in (9, 10, 13) for b in res) else ""
        self.out.setPlainText(self._last_hex + (_TF('\n\nТекст: {0}', text) if text else "") +
                              f"\n\nC: {{{', '.join(f'0x{b:02X}' for b in res)}}}")
        _status(self.status, _TF('✓ {0} байт', len(res)), "ok")

    def _swap(self):
        if self._last_hex:
            self.mode.setCurrentIndex(0)
            self.inp.setPlainText(self._last_hex)
        else:
            self.inp.setPlainText(self.out.toPlainText())


# ============================== regex / printf ==============================
class TextToolsTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        sp = QSplitter(Qt.Orientation.Horizontal)
        # regex
        w = QWidget()
        rl = QVBoxLayout(w)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel(_T("<b>Регулярні вирази</b> — перевірка на рядках логу (Python re ≈ PCRE)")))
        self.rx = LineEdit()
        self.rx.setFont(mono_font(10))
        self.rx.setText(r"temp=(?P<temp>-?\d+\.\d+)\s+hum=(?P<hum>\d+)")
        self.rx.textChanged.connect(self._regex)
        rl.addLayout(field(_T("Шаблон"), self.rx))
        r = QHBoxLayout()
        self.f_i = CheckBox(_T("Без регістру"))
        self.f_m = CheckBox(_T("Багаторядковий (^ $)"))
        self.f_m.setChecked(True)
        for c in (self.f_i, self.f_m):
            c.toggled.connect(self._regex)
            r.addWidget(c)
        r.addStretch(1)
        rl.addLayout(r)
        self.rx_text = QPlainTextEdit()
        self.rx_text.setFont(mono_font(10))
        self.rx_text.setPlainText("I (1234) app: temp=23.50 hum=41\nI (2234) app: temp=-1.25 hum=40\nW (3000) wifi: retry 3")
        self.rx_text.textChanged.connect(self._regex)
        rl.addWidget(self.rx_text, 1)
        self.rx_out = _table(["#", _T("Збіг"), _T("Групи")])
        rl.addWidget(self.rx_out, 1)
        self.rx_status = QLabel("")
        rl.addWidget(self.rx_status)
        sp.addWidget(w)
        # printf
        w = QWidget()
        pl = QVBoxLayout(w)
        pl.setContentsMargins(8, 0, 0, 0)
        pl.addWidget(QLabel(_T("<b>printf</b> — що надрукує і які типи аргументів очікує")))
        self.pf = LineEdit()
        self.pf.setFont(mono_font(10))
        self.pf.setText(r"T=%6.2f C, id=%08lX, n=%u, s=%-6s|")
        self.pf.textChanged.connect(self._printf)
        pl.addLayout(field(_T("Формат"), self.pf))
        self.pa = LineEdit()
        self.pa.setFont(mono_font(10))
        self.pa.setText('23.456, 0xBEEF, -1, "ok"')
        self.pa.textChanged.connect(self._printf)
        pl.addLayout(field(_T("Аргументи через кому"), self.pa))
        self.pf_out = LineEdit()
        self.pf_out.setReadOnly(True)
        self.pf_out.setFont(mono_font(11))
        pl.addLayout(field(_T("Результат"), self.pf_out))
        self.pf_specs = _table([_T("Специфікатор"), _T("Очікуваний тип")])
        pl.addWidget(self.pf_specs, 1)
        cheat = QLabel(_T("Пам'ятка: %d int · %u unsigned · %ld/%lu long (uint32_t на ARM/ESP = long!) · %lld int64 · "
                       "%x hex · %08X з нулями · %f double · %.2f 2 знаки · %e експонента · %s рядок · %c символ · "
                       "%p вказівник · %zu size_t · %% знак %. Для uint32_t переносно: \"%\" PRIu32 з <inttypes.h>. "
                       "У newlib-nano %f вимкнено — додайте -u _printf_float."))
        cheat.setWordWrap(True)
        cheat.setStyleSheet("color: gray; font-size: 11px;")
        pl.addWidget(cheat)
        sp.addWidget(w)
        lay.addWidget(sp)
        self._regex()
        self._printf()

    def _regex(self, *_):
        flags = (re.I if self.f_i.isChecked() else 0) | (re.M if self.f_m.isChecked() else 0)
        try:
            rx = re.compile(self.rx.text(), flags)
        except re.error as e:
            _status(self.rx_status, f"⚠ {e}", "err")
            self.rx_out.setRowCount(0)
            return
        ms = list(rx.finditer(self.rx_text.toPlainText()))[:500]
        self.rx_out.setRowCount(len(ms))
        for i, m in enumerate(ms):
            g = m.groupdict()
            gs = ", ".join(f"{k}={v}" for k, v in g.items()) if g else ", ".join(f"${k + 1}={v}" for k, v in enumerate(m.groups()))
            for c, v in enumerate((str(i + 1), m.group(0), gs)):
                self.rx_out.setItem(i, c, QTableWidgetItem(v))
        _status(self.rx_status, _TF('Збігів: {0}', len(ms)) + (_T(" · іменовані групи (?P<name>…) підходять для «Власного протоколу»")
                                                         if rx.groupindex else ""), "ok" if ms else "warn")

    def _printf(self, *_):
        specs = coding.printf_specs(self.pf.text())
        self.pf_specs.setRowCount(len(specs))
        for i, (s, t) in enumerate(specs):
            self.pf_specs.setItem(i, 0, QTableWidgetItem(s))
            self.pf_specs.setItem(i, 1, QTableWidgetItem(t))
        args = [a for a in re.findall(r'"[^"]*"|\'.\'|[^,]+', self.pa.text()) if a.strip()]
        try:
            self.pf_out.setText(coding.c_printf(self.pf.text(), args))
            self.pf_out.setStyleSheet("")
        except Exception as e:
            self.pf_out.setText(f"⚠ {e}")
            self.pf_out.setStyleSheet(f"color: {kind_color('err')};")


# ============================== генератор таблиць ==============================
class _Preview(QWidget):
    def __init__(self):
        super().__init__()
        self.values = []
        self.setMinimumHeight(160)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(8, 8, -8, -8)
        p.setPen(QPen(QColor(128, 128, 128, 90), 1))
        p.drawRect(r)
        v = self.values
        if len(v) < 2:
            return
        lo, hi = min(v), max(v)
        span = (hi - lo) or 1
        path = QPainterPath()
        for i, y in enumerate(v):
            pt = QPointF(r.left() + i / (len(v) - 1) * r.width(), r.bottom() - (y - lo) / span * r.height())
            path.moveTo(pt) if i == 0 else path.lineTo(pt)
        p.setPen(QPen(QColor("#38bdf8"), 2))
        p.drawPath(path)
        p.setPen(QColor(128, 128, 128))
        p.drawText(r.adjusted(4, 2, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, f"{hi:g}")
        p.drawText(r.adjusted(4, 0, 0, -2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, f"{lo:g}")


class TableGenTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        top = QHBoxLayout()
        f = QFormLayout()
        self.kind = ComboBox()
        for k, n in coding.TABLES:
            self.kind.addItem(n, userData=k)
        self.kind.currentIndexChanged.connect(self._kind)
        f.addRow(_T("Функція:"), self.kind)
        self.n = SpinBox()
        self.n.setRange(2, 4096)
        self.n.setValue(64)
        f.addRow(_T("Точок:"), self.n)
        self.lo = LineEdit()
        self.lo.setText("0")
        f.addRow(_T("Мінімум:"), self.lo)
        self.hi = LineEdit()
        self.hi.setText("255")
        f.addRow(_T("Максимум:"), self.hi)
        self.extra = LineEdit()
        f.addRow(_T("Параметри:"), self.extra)
        self.extra_hint = QLabel("")
        self.extra_hint.setStyleSheet("color: gray; font-size: 11px;")
        self.extra_hint.setWordWrap(True)
        f.addRow("", self.extra_hint)
        self.ctype = ComboBox()
        for t in ("auto", "uint8_t", "int8_t", "uint16_t", "int16_t", "uint32_t", "int32_t", "float"):
            self.ctype.addItem(t)
        f.addRow(_T("Тип C:"), self.ctype)
        self.name = LineEdit()
        self.name.setText("sine_table")
        f.addRow(_T("Ім'я масиву:"), self.name)
        self.hexfmt = CheckBox(_T("Значення в HEX"))
        f.addRow("", self.hexfmt)
        top.addLayout(f, 1)
        self.preview = _Preview()
        top.addWidget(self.preview, 2)
        lay.addLayout(top)
        for w in (self.lo, self.hi, self.extra, self.name):
            w.textChanged.connect(self._gen)
        self.n.valueChanged.connect(self._gen)
        self.ctype.currentIndexChanged.connect(self._gen)
        self.hexfmt.toggled.connect(self._gen)
        r = QHBoxLayout()
        self.status = QLabel("")
        r.addWidget(self.status, 1)
        b = PushButton(_T("📋 Копіювати"))
        b.clicked.connect(lambda: copy_text(self.out.toPlainText()))
        r.addWidget(b)
        lay.addLayout(r)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(mono_font(10))
        lay.addWidget(self.out, 1)
        self._kind()

    HINTS = {
        "gamma": ("gamma=2.2", _T("gamma — показник (2.2–2.8 для LED). Вхід — індекс 0…N-1, вихід — ШІМ.")),
        "ntc": ("r25=10000 b=3950 rf=10000 bits=12", _T("Індекс таблиці = відлік АЦП >> (bits − log2 N). Значення — °C × 10. NTC знизу.")),
        "expr": ("expr=127+127*sin(2*pi*x)", _T("Змінні: i, x (0…1), n; функції math: sin, cos, exp, log, sqrt, pi…")),
    }

    def _kind(self, *_):
        k = self.kind.currentData()
        ex, hint = self.HINTS.get(k, ("", _T("Значення масштабуються в діапазон мінімум…максимум.")))
        self.extra.setText(ex)
        self.extra_hint.setText(hint)
        self.name.setText({"gamma": "gamma_table", "ntc": "ntc_table", "expr": "table"}.get(k, f"{k}_table"))
        self._gen()

    def _gen(self, *_):
        p = {}
        for m in re.finditer(r"(\w+)\s*=\s*(\S+)", self.extra.text()):
            p[m.group(1)] = m.group(2)
        if self.kind.currentData() == "expr":
            p["expr"] = self.extra.text().split("=", 1)[1] if "=" in self.extra.text() else self.extra.text()
        try:
            vals = coding.gen_table(self.kind.currentData(), self.n.value(), float(self.lo.text() or 0),
                                    float(self.hi.text() or 0), p)
            ctype, code = coding.c_table(vals, re.sub(r"\W", "_", self.name.text() or "table"), self.ctype.currentText(),
                                         fmt_hex=self.hexfmt.isChecked())
        except Exception as e:
            _status(self.status, f"⚠ {e}", "err")
            return
        self.preview.values = vals
        self.preview.update()
        self.out.setPlainText(code)
        size = len(vals) * {"uint8_t": 1, "int8_t": 1, "uint16_t": 2, "int16_t": 2}.get(ctype, 4)
        _status(self.status, _TF('✓ {0} значень, {1}, {2} байт flash', len(vals), ctype, size), "ok")
