"""Інструменти розробника: CRC / контрольні суми (з пошуком алгоритму), конвертер чисел,
перетворення даних (Text/HEX/Base64/C-масив), аналіз файлу (хеші, hex-дамп, C-масив)."""
from core.i18n import _T, _TF
import base64
import binascii
import hashlib
import math
import os
import struct

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                             QMessageBox, QPlainTextEdit, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
                             QVBoxLayout, QWidget)
from qfluentwidgets import (
    CaptionLabel, CheckBox, ComboBox, LineEdit, PrimaryPushButton, PushButton, SpinBox, ToolButton,
)
from qfluentwidgets import FluentIcon as FIF
from core.ui import (
    Card, PageHeader, copy_text, escape_text_to_bytes, field, human_size, mono_font, parse_hex_bytes, parse_int,
    set_kind_color, set_secondary, theme_icon,
)

from . import crc as crcmod


def bytes_from_input(text, mode):
    if mode == "hex":
        return parse_hex_bytes(text)
    if mode == "escaped":
        return escape_text_to_bytes(text)
    if mode == "base64":
        return base64.b64decode("".join(text.split()), validate=True)
    return text.encode("utf-8")


def c_array(data, name="data", per_line=12):
    lines = []
    for i in range(0, len(data), per_line):
        lines.append("    " + ", ".join(f"0x{b:02X}" for b in data[i:i + per_line]) + ",")
    body = "\n".join(lines)
    return f"const uint8_t {name}[{len(data)}] = {{\n{body}\n}};\nconst size_t {name}_len = {len(data)};\n"


def hexdump(data, base=0, limit=64 * 1024):
    out = []
    for off in range(0, min(len(data), limit), 16):
        row = data[off:off + 16]
        hx = " ".join(f"{b:02X}" for b in row[:8]) + "  " + " ".join(f"{b:02X}" for b in row[8:])
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        out.append(f"{base + off:08X}  {hx:<49} |{asc}|")
    if len(data) > limit:
        out.append(_TF('… показано {0} з {1}', human_size(limit), human_size(len(data))))
    return "\n".join(out)


class _Job(QThread):
    done = pyqtSignal(object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn())
        except Exception as e:
            self.done.emit(e)


# =============================== CRC ===============================
class CrcTab(QWidget):
    def __init__(self):
        super().__init__()
        self._file_data = None
        self._job = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        r = QHBoxLayout()
        self.mode = ComboBox()
        for k, v in (("hex", _T("HEX-байти")), ("text", _T("Текст (UTF-8)")), ("escaped", _T("Текст з \\n \\xNN")), ("base64", "Base64")):
            self.mode.addItem(v, userData=k)
        self.mode.currentIndexChanged.connect(self._schedule)
        r.addLayout(field(_T("Вхідні дані"), self.mode))
        b_file = PushButton(FIF.DOCUMENT, _T("Файл…"))
        b_file.clicked.connect(self._pick_file)
        r.addLayout(field(" ", b_file))
        r.addStretch(1)
        ll.addLayout(r)
        self.input = QPlainTextEdit()
        self.input.setFont(mono_font(10.5))
        self.input.setPlaceholderText(_T("Напр.: 01 03 00 00 00 0A   або текст 123456789"))
        self.input.textChanged.connect(self._on_text)
        ll.addWidget(self.input, 1)
        self.info = CaptionLabel("")
        set_secondary(self.info)
        ll.addWidget(self.info)

        rev = Card(_T("Який це CRC?"), _T("Вставте дані і значення CRC з пакета — знайду алгоритми, що дають саме його "
                                     "(перевіряю обидва порядки байтів)."))
        rr = QHBoxLayout()
        self.expected = LineEdit()
        self.expected.setPlaceholderText(_T("напр. 0xC5CD або CD C5"))
        rr.addWidget(self.expected, 1)
        b_find = PrimaryPushButton(_T("Знайти"))
        b_find.clicked.connect(self._reverse)
        rr.addWidget(b_find)
        rev.body.addLayout(rr)
        self.rev_result = QLabel("")
        self.rev_result.setWordWrap(True)
        self.rev_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rev.body.addWidget(self.rev_result)
        ll.addWidget(rev)

        cust = Card(_T("Власний CRC"))
        g = QGridLayout()
        self.c_width = SpinBox()
        self.c_width.setRange(8, 64)
        self.c_width.setValue(16)
        self.c_poly = LineEdit()
        self.c_poly.setText("0x1021")
        self.c_init = LineEdit()
        self.c_init.setText("0xFFFF")
        self.c_xor = LineEdit()
        self.c_xor.setText("0x0000")
        self.c_refin = CheckBox("RefIn")
        self.c_refout = CheckBox("RefOut")
        for i, (lbl, w) in enumerate(((_T("Ширина"), self.c_width), (_T("Поліном"), self.c_poly), ("Init", self.c_init),
                                      ("XorOut", self.c_xor))):
            g.addLayout(field(lbl, w), 0, i)
        g.addWidget(self.c_refin, 1, 0)
        g.addWidget(self.c_refout, 1, 1)
        self.c_result = QLabel("")
        self.c_result.setFont(mono_font(10.5))
        self.c_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        g.addWidget(self.c_result, 1, 2, 1, 2)
        for w in (self.c_poly, self.c_init, self.c_xor):
            w.textChanged.connect(self._schedule)
        self.c_width.valueChanged.connect(self._schedule)
        self.c_refin.toggled.connect(self._schedule)
        self.c_refout.toggled.connect(self._schedule)
        cust.body.addLayout(g)
        ll.addWidget(cust)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([_T("Алгоритм"), _T("Значення"), _T("Байти LE"), _T("Байти BE"), _T("Примітка")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFont(mono_font(10))
        self.table.setToolTip(_T("Подвійний клік — скопіювати значення клітинки"))
        self.table.cellDoubleClicked.connect(lambda r, c: copy_text(self.table.item(r, c).text()))
        rl.addWidget(self.table, 1)
        self.hashes = QLabel("")
        self.hashes.setFont(mono_font(9.5))
        self.hashes.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.hashes.setWordWrap(True)
        rl.addWidget(self.hashes)
        split.addWidget(right)
        split.setSizes([480, 760])
        lay.addWidget(split)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self.recompute)
        self.input.setPlainText("123456789")
        self.mode.setCurrentIndex(1)

    def _on_text(self):
        self._file_data = None
        self._schedule()

    def _schedule(self, *_):
        self._timer.start()

    def _pick_file(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Файл для CRC"))
        if not path:
            return
        with open(path, "rb") as f:
            data = f.read()
        self.input.blockSignals(True)
        self.input.setPlainText(_TF('[файл] {0}', path))
        self.input.blockSignals(False)
        self._file_data = data
        self.recompute()

    def data(self):
        if self._file_data is not None:
            return self._file_data
        return bytes_from_input(self.input.toPlainText(), self.mode.currentData())

    def recompute(self):
        try:
            data = self.data()
        except (ValueError, binascii.Error) as e:
            self.info.setText(f"⚠ {e}")
            set_kind_color(self.info, "err")
            return
        set_secondary(self.info)
        self.info.setText(_TF('{0} байт', len(data)) + (f"  ·  {human_size(len(data))}" if len(data) > 1024 else ""))
        self._custom(data)
        if len(data) > 256 * 1024:
            self.info.setText(self.info.text() + _T("  ·  рахую…"))
            self._job = _Job(lambda d=data: (crcmod.all_results(d), [(h, crcmod.hash_hex(h, d)) for h in crcmod.HASHES]))
            self._job.done.connect(self._fill)
            self._job.start()
        else:
            self._fill((crcmod.all_results(data), [(h, crcmod.hash_hex(h, data)) for h in crcmod.HASHES]))

    def _fill(self, res):
        if isinstance(res, Exception):
            self.info.setText(f"⚠ {res}")
            return
        rows, hashes = res
        self.table.setRowCount(len(rows))
        for r, (name, width, value, note) in enumerate(rows):
            vals = [name, crcmod.fmt_value(value, width),
                    crcmod.value_bytes(value, width, True).hex(" ").upper(),
                    crcmod.value_bytes(value, width, False).hex(" ").upper(), note]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(v))
        # довгі хеші — рядками по 64 символи, щоб не розпирали сторінку по ширині
        self.hashes.setText("<br>".join(f"<b>{h.upper()}</b>: " + "<br>&nbsp;&nbsp;".join(v[i:i + 64] for i in range(0, len(v), 64))
                                        for h, v in hashes))
        self.info.setText(self.info.text().replace(_T("  ·  рахую…"), ""))

    def _custom(self, data):
        try:
            spec = crcmod.custom_spec(self.c_width.value(), parse_int(self.c_poly.text(), 0),
                                      parse_int(self.c_init.text(), 0), self.c_refin.isChecked(),
                                      self.c_refout.isChecked(), parse_int(self.c_xor.text(), 0))
            v = crcmod.crc_compute(spec, data[:2 * 1024 * 1024])
            self.c_result.setText(f"= {crcmod.fmt_value(v, spec.width)}   (check «123456789»: "
                                  f"{crcmod.fmt_value(spec.check, spec.width)})")
        except Exception as e:
            self.c_result.setText(f"⚠ {e}")

    def _reverse(self):
        try:
            data = self.data()
        except Exception as e:
            self.rev_result.setText(f"⚠ {e}")
            return
        raw = self.expected.text().strip()
        cands = set()
        try:
            if raw.lower().startswith("0x") or (" " not in raw and len(raw) <= 16):
                v = int(raw, 16) if not raw.lower().startswith("0x") else int(raw, 0)
                cands.add(v)
                n = max(1, (v.bit_length() + 7) // 8)
                cands.add(int.from_bytes(v.to_bytes(n, "big"), "little"))
            else:
                b = parse_hex_bytes(raw)
                cands.add(int.from_bytes(b, "big"))
                cands.add(int.from_bytes(b, "little"))
        except Exception:
            self.rev_result.setText(_T("⚠ Введіть значення у HEX"))
            return
        hits = []
        for name, width, value, note in crcmod.all_results(data):
            if value in cands:
                hits.append(f"✅ <b>{name}</b> = {crcmod.fmt_value(value, width)}")
        # також спробувати без останніх 1..8 байтів (якщо вставили пакет разом з CRC)
        if not hits and len(data) > 2:
            for cut in (1, 2, 4, 8):
                if cut >= len(data):
                    break
                for name, width, value, note in crcmod.all_results(data[:-cut]):
                    if value in cands:
                        hits.append(_TF('✅ <b>{0}</b> = {1} (по даних без останніх {2} байт)', name, crcmod.fmt_value(value, width), cut))
        self.rev_result.setText("<br>".join(hits) if hits else _T("Не знайдено серед відомих алгоритмів. "
                                                               "Спробуйте інші межі даних або «Власний CRC»."))


# =========================== Конвертер чисел ===========================
class NumberTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.value = LineEdit()
        self.value.setFont(mono_font(12))
        self.value.setPlaceholderText(_T("255, 0xFF, 0b1010, -12, 3.14, 'A', або байти «DB 0F 49 40»"))
        self.value.textChanged.connect(self.update_all)
        r.addLayout(field(_T("Значення"), self.value), 1)
        self.kind = ComboBox()
        for k, v in (("auto", _T("Автовизначення")), ("int", _T("Ціле")), ("float", "Float (IEEE754)"), ("bytes", _T("HEX-байти"))):
            self.kind.addItem(v, userData=k)
        self.kind.currentIndexChanged.connect(self.update_all)
        r.addLayout(field(_T("Як розуміти"), self.kind))
        self.order = ComboBox()
        self.order.addItem("Little-endian (STM32/ESP32/x86)", userData="<")
        self.order.addItem(_T("Big-endian (мережевий)"), userData=">")
        self.order.currentIndexChanged.connect(self.update_all)
        r.addLayout(field(_T("Порядок байтів"), self.order))
        lay.addLayout(r)
        self.out = QTableWidget(0, 2)
        self.out.setHorizontalHeaderLabels([_T("Подання"), _T("Значення")])
        self.out.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.out.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.out.verticalHeader().setVisible(False)
        self.out.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.out.setFont(mono_font(11))
        self.out.cellDoubleClicked.connect(lambda r, c: copy_text(self.out.item(r, 1).text()))
        self.out.setToolTip(_T("Подвійний клік — скопіювати"))
        lay.addWidget(self.out, 1)
        self.bits = QLabel("")
        self.bits.setFont(mono_font(11))
        self.bits.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.bits)
        self.value.setText("0x40490FDB")

    def _rows(self, rows):
        self.out.setRowCount(len(rows))
        for i, (a, b) in enumerate(rows):
            self.out.setItem(i, 0, QTableWidgetItem(a))
            self.out.setItem(i, 1, QTableWidgetItem(b))

    def update_all(self, *_):
        s = self.value.text().strip()
        o = self.order.currentData()
        kind = self.kind.currentData()
        rows = []
        if not s:
            self._rows([])
            self.bits.setText("")
            return
        try:
            if kind == "bytes" or (kind == "auto" and " " in s and all(len(t) <= 4 for t in s.split())):
                data = parse_hex_bytes(s)
                rows.append((_T("Байти"), data.hex(" ").upper()))
                n = len(data)
                for size, fmt_i, fmt_u, fname in ((1, "b", "B", None), (2, "h", "H", "e"), (4, "i", "I", "f"),
                                                  (8, "q", "Q", "d")):
                    if n >= size:
                        chunk = data[:size]
                        rows.append((f"int{size * 8}", str(struct.unpack(o + fmt_i, chunk)[0])))
                        rows.append((f"uint{size * 8}", str(struct.unpack(o + fmt_u, chunk)[0]) +
                                     f"   (0x{struct.unpack(o + fmt_u, chunk)[0]:0{size * 2}X})"))
                        if fname:
                            rows.append((f"float{size * 8}", repr(struct.unpack(o + fname, chunk)[0])))
                rows.append(("ASCII", "".join(chr(b) if 32 <= b < 127 else "." for b in data)))
                self._rows(rows)
                self.bits.setText("")
                return
            if kind == "float" or (kind == "auto" and any(c in s.lower() for c in ".e") and not s.lower().startswith("0x")
                                   and "inf" not in s.lower()) or s.lower() in ("inf", "-inf", "nan"):
                f = float(s)
                b32 = struct.pack(o + "f", f)
                b64 = struct.pack(o + "d", f)
                back = struct.unpack(o + "f", b32)[0]
                rows += [(_T("float32 байти"), b32.hex(" ").upper()),
                         (_T("float32 як uint32"), f"0x{struct.unpack('<I', struct.pack('<f', f))[0]:08X}"),
                         (_T("float32 точне значення"), repr(back)),
                         (_T("Похибка float32"), f"{abs(back - f):.3e}" if math.isfinite(f) else "—"),
                         (_T("float64 байти"), b64.hex(" ").upper()),
                         (_T("float64 як uint64"), f"0x{struct.unpack('<Q', struct.pack('<d', f))[0]:016X}")]
                u = struct.unpack("<I", struct.pack("<f", f))[0]
                self.bits.setText(_TF('float32: знак {0} | експонента {1:08b} ({2:+d}) | мантиса {3:023b}', u >> 31, (u >> 23) & 0xFF, ((u >> 23) & 0xFF) - 127, u & 0x7FFFFF))
                self._rows(rows)
                return
            if len(s) == 3 and s[0] == s[2] == "'":
                v = ord(s[1])
            else:
                v = int(s.replace("_", ""), 0)
            rows += [("DEC", str(v)), ("HEX", f"0x{v:X}" if v >= 0 else f"-0x{-v:X}"),
                     ("BIN", f"0b{v:b}" if v >= 0 else f"-0b{-v:b}"), ("OCT", f"0o{v:o}" if v >= 0 else f"-0o{-v:o}")]
            for bits in (8, 16, 32, 64):
                lo, hi = -(1 << (bits - 1)), (1 << bits) - 1
                if lo <= v <= hi:
                    u = v & ((1 << bits) - 1)
                    sgn = u - (1 << bits) if u >= (1 << (bits - 1)) else u
                    b = u.to_bytes(bits // 8, "little" if o == "<" else "big")
                    rows.append((_TF('{0}-біт', bits), _TF("uint {0}   int {1}   0x{2}   байти {3}", u, sgn, f"{u:0{bits // 4}X}", b.hex(' ').upper())))
            if 0 <= v <= 0xFFFFFFFF:
                rows.append((_T("uint32 як float32"), repr(struct.unpack("<f", struct.pack("<I", v))[0])))
            if 0 <= v < 0x110000:
                try:
                    ch = chr(v)
                    if ch.isprintable():
                        rows.append((_T("Символ"), ch))
                except ValueError:
                    pass
            nbits = max(8, ((max(v, 0).bit_length() + 7) // 8) * 8) if v >= 0 else 32
            u = v & ((1 << nbits) - 1)
            groups = f"{u:0{nbits}b}"
            self.bits.setText(_T("Біти: ") + " ".join(groups[i:i + 4] for i in range(0, len(groups), 4)) +
                              _TF('   ({0} одиниць)', bin(u).count('1')))
            self._rows(rows)
        except Exception as e:
            self._rows([(_T("Помилка"), str(e))])
            self.bits.setText("")


# =========================== Перетворення даних ===========================
FORMATS = [("text", _T("Текст UTF-8")), ("escaped", _T("Текст з escape (\\n, \\xNN)")), ("hex", "HEX"),
           ("hexc", "HEX 0x.., "), ("base64", "Base64"), ("carray", _T("C-масив")), ("python", "Python bytes")]


class ConvertTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.src = ComboBox()
        for k, v in FORMATS[:5]:
            self.src.addItem(v, userData=k)
        self.dst = ComboBox()
        for k, v in FORMATS:
            self.dst.addItem(v, userData=k)
        self.src.setCurrentIndex(0)
        self.dst.setCurrentIndex(2)
        r.addLayout(field(_T("З формату"), self.src))
        b_sw = ToolButton(FIF.SYNC)
        b_sw.setToolTip(_T("Поміняти формати місцями"))
        b_sw.clicked.connect(self._swap)
        r.addLayout(field(" ", b_sw))
        r.addLayout(field(_T("У формат"), self.dst))
        r.addStretch(1)
        self.lbl = CaptionLabel("")
        set_secondary(self.lbl)
        r.addWidget(self.lbl)
        lay.addLayout(r)
        split = QSplitter(Qt.Orientation.Vertical)
        self.a = QPlainTextEdit()
        self.a.setFont(mono_font(10.5))
        self.a.setPlaceholderText(_T("Вхідні дані…"))
        self.b = QPlainTextEdit()
        self.b.setFont(mono_font(10.5))
        self.b.setReadOnly(True)
        split.addWidget(self.a)
        split.addWidget(self.b)
        lay.addWidget(split, 1)
        self.a.textChanged.connect(self.convert)
        self.src.currentIndexChanged.connect(self.convert)
        self.dst.currentIndexChanged.connect(self.convert)

    def _swap(self):
        out = self.b.toPlainText()
        d = self.dst.currentIndex()
        if d < 5:
            s = self.src.currentIndex()
            self.src.setCurrentIndex(d)
            self.dst.setCurrentIndex(s)
            self.a.setPlainText(out)

    def convert(self, *_):
        try:
            data = bytes_from_input(self.a.toPlainText(), self.src.currentData())
        except Exception as e:
            self.b.setPlainText(f"⚠ {e}")
            return
        k = self.dst.currentData()
        if k == "text":
            out = data.decode("utf-8", "replace")
        elif k == "escaped":
            out = "".join(chr(b) if 32 <= b < 127 and b != 92 else {10: "\\n", 13: "\\r", 9: "\\t", 92: "\\\\"}.get(b, f"\\x{b:02X}")
                          for b in data)
        elif k == "hex":
            out = data.hex(" ").upper()
        elif k == "hexc":
            out = ", ".join(f"0x{b:02X}" for b in data)
        elif k == "base64":
            out = base64.b64encode(data).decode()
        elif k == "carray":
            out = c_array(data)
        else:
            out = repr(data)
        self.b.setPlainText(out)
        self.lbl.setText(_TF('{0} байт', len(data)))


# =============================== Файл ===============================
class FileTab(QWidget):
    def __init__(self):
        super().__init__()
        self.data = b""
        self.path = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        b = PrimaryPushButton(FIF.FOLDER, _T("Відкрити файл…"))
        b.clicked.connect(self.pick)
        r.addWidget(b)
        self.lbl = CaptionLabel(_T("Перетягніть або оберіть бінарник / прошивку"))
        set_secondary(self.lbl)
        r.addWidget(self.lbl, 1)
        self.name = LineEdit()
        self.name.setText("firmware_bin")
        self.name.setFixedWidth(180)
        r.addLayout(field(_T("Ім'я C-масиву"), self.name))
        b2 = PushButton(FIF.SAVE, _T("Зберегти .h"))
        b2.clicked.connect(self.save_header)
        r.addLayout(field(" ", b2))
        lay.addLayout(r)
        self.info = QLabel("")
        self.info.setFont(mono_font(10))
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.info)
        self.dump = QPlainTextEdit()
        self.dump.setReadOnly(True)
        self.dump.setFont(mono_font(10))
        self.dump.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        lay.addWidget(self.dump, 1)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls:
            self.load(urls[0].toLocalFile())

    def pick(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Файл"), "", _T("Прошивки (*.bin *.hex *.elf *.uf2);;Усі (*)"))
        if path:
            self.load(path)

    def load(self, path):
        with open(path, "rb") as f:
            self.data = f.read()
        self.path = path
        d = self.data
        self.lbl.setText(path)
        info = [_TF('Розмір: {0} байт ({1})', len(d), human_size(len(d))),
                f"CRC-32: 0x{crcmod.crc_compute(crcmod.BY_NAME['CRC-32 (ISO-HDLC, zlib)'], d):08X}   "
                f"STM32 HW CRC: 0x{crcmod.stm32_hw_crc32(d):08X}",
                f"MD5: {hashlib.md5(d).hexdigest()}",
                f"SHA-256: {hashlib.sha256(d).hexdigest()}"]
        info.append(_T("Тип: ") + guess_type(d))
        self.info.setText("\n".join(info))
        self.dump.setPlainText(hexdump(d))

    def save_header(self):
        if not self.data:
            QMessageBox.information(self, _T("Файл"), _T("Спочатку відкрийте файл."))
            return
        name = self.name.text().strip() or "data"
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти C-заголовок"), name + ".h", "C header (*.h)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(_TF('// Згенеровано з {0}\n#pragma once\n#include <stdint.h>\n#include <stddef.h>\n\n', os.path.basename(self.path)))
                f.write(c_array(self.data, name))


def guess_type(d):
    if d[:4] == b"\x7fELF":
        return _T("ELF (потрібно конвертувати в .bin для прошивки)")
    if d[:1] == b":" and all(c in b"0123456789ABCDEFabcdef:\r\n" for c in d[:200]):
        return "Intel HEX"
    if d[:4] == b"UF2\n":
        return "UF2 (RP2040 / ESP32-S2/S3 / nRF)"
    if d[:1] == b"\xE9" and len(d) > 24:
        chip_ids = {0: "ESP32", 2: "ESP32-S2", 5: "ESP32-C3", 9: "ESP32-S3", 12: "ESP32-C2", 13: "ESP32-C6",
                    16: "ESP32-H2", 18: "ESP32-P4", 23: "ESP32-C5", 20: "ESP32-C61"}
        cid = int.from_bytes(d[12:14], "little")
        return _TF('Образ ESP (magic 0xE9), сегментів {0}, chip_id {1} → {2}', d[1], cid, chip_ids.get(cid, '?'))
    if len(d) >= 8:
        sp, rv = struct.unpack("<II", d[:8])
        if 0x20000000 <= sp <= 0x2010_0000 and (0x0800_0000 <= rv < 0x0820_0000 or rv < 0x0010_0000) and rv & 1:
            return _TF('ARM Cortex-M бінарник (STM32): SP=0x{0:08X}, Reset=0x{1:08X}', sp, rv)
    return _T("Невідомий / сирі дані")


class ToolsPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.addWidget(PageHeader("🧮", _T("Інструменти розробника"),
                                 _T("CRC, конвертер чисел, калькулятори схем, C-структури, кодування кадрів, regex/printf, таблиці, розмір прошивки")))
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.crc = CrcTab()
        self.tabs.addTab(self.crc, theme_icon(FIF.FINGERPRINT), _T("CRC / контрольні суми"))
        self.tabs.addTab(NumberTab(), theme_icon(FIF.SYNC), _T("Конвертер чисел"))
        self.tabs.addTab(ConvertTab(), theme_icon(FIF.FONT), _T("Перетворення даних"))
        self.file_tab = FileTab()
        self.tabs.addTab(self.file_tab, theme_icon(FIF.DOCUMENT), _T("Файл / C-масив"))
        from .devtools.calc_tab import CalcTab
        from .devtools.elf_size import ElfSizeTab
        from .devtools.tabs import CodecTab, StructTab, TableGenTab, TextToolsTab
        self.tabs.addTab(CalcTab(), theme_icon(FIF.UNIT), _T("Калькулятори"))
        self.tabs.addTab(StructTab(), theme_icon(FIF.LAYOUT), _T("C-структури"))
        self.tabs.addTab(CodecTab(), theme_icon(FIF.ZIP_FOLDER), _T("Кодування кадрів"))
        self.tabs.addTab(TextToolsTab(), theme_icon(FIF.SEARCH), "Regex / printf")
        self.tabs.addTab(TableGenTab(), theme_icon(FIF.MARKET), _T("Генератор таблиць"))
        self.elf_tab = ElfSizeTab()
        self.tabs.addTab(self.elf_tab, theme_icon(FIF.PIE_SINGLE), _T("Розмір прошивки"))
        lay.addWidget(self.tabs, 1)

    def heightForWidth(self, width):
        # оболонка кладе сторінку в QScrollArea, а та бере висоту з heightForWidth («бажана» висота з
        # перенесенням рядків) — сторінка ставала вищою за вікно; беремо мінімальну висоту
        return self.minimumSizeHint().height()
