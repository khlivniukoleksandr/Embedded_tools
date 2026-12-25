"""Редактор власних протоколів: опис формату, перевірка на прикладі з розміткою байтів, автопідбір формату за
захопленими даними, конструктор кадрів (зібрати → скопіювати / надіслати), генерація коду C і Python."""
from core.i18n import _T, _TF
import copy
import html
import json
import uuid

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                             QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QListWidget, QMessageBox,
                             QPlainTextEdit, QSpinBox, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
                             QTabWidget, QTextBrowser, QVBoxLayout, QWidget)
from qfluentwidgets import CaptionLabel, ComboBox, LineEdit, PrimaryPushButton, PushButton
from qfluentwidgets import FluentIcon as FIF
from core.ui import mono_font, set_secondary, theme_icon
from core.theme import color

from core.app_settings import settings
from .custom import (FIELD_TYPES, NO_CRC, annotate, checksum_names, codegen_c, codegen_py, detect, encode_frame,
                     fields_for, new_spec, parse_type_names, sample_bytes, test_parse, validate)

COLS = [_T("Назва"), _T("Тип"), _T("Зсув"), _T("N / біт"), _T("Ширина"), _T("К-сть"), _T("Масштаб"), _T("+ Зсув"),
        _T("Од."), _T("Перелік"), _T("Для типу"), _T("Порядок")]
C_NAME, C_TYPE, C_OFF, C_N, C_W, C_CNT, C_SC, C_ADD, C_UNIT, C_ENUM, C_FOR, C_END = range(12)
COL_TIPS = {
    C_OFF: _T("Зсув від початку кадру; від'ємний — від кінця (−3 = три байти до кінця)"),
    C_N: _T("char/bytes — довжина; bits — номер першого біта (0 = молодший)"),
    C_W: _T("bits — скільки бітів (1…32)"),
    C_CNT: _T("Масив: кількість елементів підряд (1 — звичайне поле)"),
    C_ENUM: _T("Назви значень: 0=OFF, 1=ON, 2=FAULT"),
    C_FOR: _T("Номер або назва типу повідомлення; порожньо — поле є в усіх кадрах"),
}
KIND_ITEMS = [("binary", _T("Бінарний кадр")), ("text", _T("Текст: регулярний вираз")), ("csv", _T("Текст: CSV")),
              ("kv", _T("Текст: key=value")), ("json", _T("Текст: JSON-рядки"))]
FRAMING_ITEMS = [("none", _T("немає (sync + довжина)")), ("cobs", "COBS (0x00)"), ("slip", "SLIP (0xC0)"),
                 ("hdlc", "HDLC (0x7E)"), ("delim", _T("роздільник"))]
EXAMPLES = {
    "binary": _T("AA 55 04 01 85 FF E4 0C xx xx   ← вставте один або кілька кадрів у HEX (або «З файлу…», "
                 "«Із захоплених»); зібрати правильний кадр — у вкладці «Конструктор кадру»"),
    "text": "T=21.5;H=40", "csv": "21.5,40,3.3", "kv": "temp=21.5 hum=40", "json": '{"temp": 21.5, "hum": 40}',
}
ROLE_COLOR = {"sync": "#8e44ad", "len": "#2980b9", "type": "#16a085", "crc": "#c0392b", "err": "#e67e22"}
FIELD_COLORS = ["#d35400", "#27ae60", "#2c3e50", "#7f8c8d", "#b7950b", "#1f618d", "#a93226", "#117864"]


def _spin(lo, hi, val):
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(int(val))
    return s


def _combo(items, cur=None):
    cb = QComboBox()
    for data, title in items:
        cb.addItem(title, data)
    if cur is not None:
        cb.setCurrentIndex(max(0, cb.findData(cur)))
    return cb


def _parse_value(text):
    t = text.strip()
    if not t:
        return None
    if "," in t and not t.startswith(('"', "'")):
        return [_parse_value(x) for x in t.strip("[]()").split(",")]
    if t.startswith(('"', "'")):
        return t.strip("\"'")
    try:
        return int(t, 0)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        return t


class CustomProtocolsDialog(QDialog):
    def __init__(self, parent=None, current=None, send=None, capture=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Власні протоколи"))
        scr = QGuiApplication.primaryScreen()
        h = scr.availableGeometry().height() if scr else 1000
        self.resize(1320, max(760, min(1040, h - 60)))
        self.specs = copy.deepcopy(settings.get("serial_custom_protocols") or [])
        self.chosen = None
        self._cur = -1
        self._send = send
        self._capture = capture
        root = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        for title, fn in ((_T("➕ Новий"), self._new), (_T("🔍 Новий з даних…"), self._new_from_data),
                          (_T("⧉ Дублювати"), self._dup), (_T("🗑 Видалити"), self._del),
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
        for data, title in KIND_ITEMS:
            self.e_kind.addItem(title, userData=data)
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
        self.kstack.addWidget(self._binary_panel())
        self.kstack.addWidget(self._text_panel())

        fb = QHBoxLayout()
        self.fields_lbl = QLabel(_T("<b>Поля</b>"))
        fb.addWidget(self.fields_lbl)
        fb.addStretch(1)
        for t, fn, tip in ((_T("➕ Поле"), self._add_field, ""), ("➖", self._del_field, ""),
                           ("↑", lambda: self._move_field(-1), _T("Вище")), ("↓", lambda: self._move_field(1), _T("Нижче")),
                           (_T("⇥ Зсуви підряд"), self._auto_offsets, _T("Розставити зсуви полів одне за одним після заголовка"))):
            b = PushButton(t)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            fb.addWidget(b)
        self.ft = QTableWidget(0, len(COLS))
        self.ft.setHorizontalHeaderLabels(COLS)
        for c, tip in COL_TIPS.items():
            self.ft.horizontalHeaderItem(c).setToolTip(tip)
        self.ft.verticalHeader().setVisible(False)
        hh = self.ft.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(C_NAME, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(C_ENUM, QHeaderView.ResizeMode.Stretch)
        self.ft.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.valid_lbl = QLabel("")
        self.valid_lbl.setWordWrap(True)
        self._vtimer = QTimer(self, singleShot=True, interval=400, timeout=self._validate)
        self.ft.itemChanged.connect(lambda *_: self._vtimer.start())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._test_tab(), theme_icon(FIF.ACCEPT), _T("Перевірка"))
        self.tabs.addTab(self._builder_tab(), theme_icon(FIF.LAYOUT), _T("Конструктор кадру"))
        self.tabs.addTab(self._code_tab(), theme_icon(FIF.CODE), _T("Код C / Python"))
        self.tabs.currentChanged.connect(self._on_tab)

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.kstack)
        up = QWidget()
        ul = QVBoxLayout(up)
        ul.setContentsMargins(0, 0, 0, 0)
        ul.addLayout(fb)
        ul.addWidget(self.ft, 1)
        ul.addWidget(self.valid_lbl)
        split.addWidget(up)
        split.addWidget(self.tabs)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 1)
        split.setSizes([250, 280, 330])
        fl.addWidget(split, 1)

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

    # ------------------------------ панелі ------------------------------
    def _binary_panel(self):
        bw = QWidget()
        bl = QHBoxLayout(bw)
        bl.setContentsMargins(0, 0, 0, 0)
        g1 = QGroupBox(_T("Кадр"))
        f1 = QFormLayout(g1)
        fr = QHBoxLayout()
        self.e_framing = _combo(FRAMING_ITEMS)
        self.e_framing.setToolTip(_T("COBS / SLIP / HDLC — байти кадру екрануються, межі кадру однозначні. "
                                     "Роздільник — кадр закінчується заданими байтами."))
        self.e_framing.currentIndexChanged.connect(self._framing_changed)
        fr.addWidget(self.e_framing)
        self.e_delim = LineEdit()
        self.e_delim.setPlaceholderText("0D 0A")
        self.e_delim.setFixedWidth(90)
        fr.addWidget(self.e_delim)
        f1.addRow(_T("Обрамлення:"), fr)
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
        self.e_lenmode.addItem(_T("Визначається обрамленням"), "framing")
        self.e_lenmode.currentIndexChanged.connect(self._framing_changed)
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
        return bw

    def _text_panel(self):
        tw = QWidget()
        tl = QFormLayout(tw)
        self.e_regex = LineEdit()
        self.e_regex.setPlaceholderText(r"T=(?P<temp>[-\d.]+);H=(?P<hum>[\d.]+)")
        self.e_regex.setFont(mono_font(10))
        self.l_regex = QLabel(_T("Регулярний вираз:"))
        tl.addRow(self.l_regex, self.e_regex)
        self.e_sep = LineEdit()
        self.e_sep.setFixedWidth(80)
        self.e_sep.setPlaceholderText(", ; \\t")
        self.l_sep = QLabel(_T("Роздільник CSV:"))
        tl.addRow(self.l_sep, self.e_sep)
        self.e_ttype = LineEdit()
        self.e_ttype.setPlaceholderText("LINE")
        tl.addRow(_T("Назва повідомлення:"), self.e_ttype)
        self.e_tpl = LineEdit()
        self.e_tpl.setFont(mono_font(10))
        self.e_tpl.setPlaceholderText("$DATA,{temp:.1f},{hum}")
        self.e_tpl.setToolTip(_T("Як симулятор і конструктор складають рядок: {temp} або {temp:.2f} — назви полів. Порожньо — за форматом."))
        tl.addRow(_T("Шаблон рядка (для симуляції):"), self.e_tpl)
        self.text_help = CaptionLabel("")
        self.text_help.setWordWrap(True)
        set_secondary(self.text_help)
        tl.addRow("", self.text_help)
        return tw

    def _test_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.sample = QPlainTextEdit()
        self.sample.setFont(mono_font(9.5))
        self.sample.setMaximumHeight(80)
        lay.addWidget(self.sample)
        tb = QHBoxLayout()
        b = PrimaryPushButton(FIF.PLAY, _T("Розібрати"))
        b.clicked.connect(self._test)
        tb.addWidget(b)
        for icon, title, fn, tip in (
                (FIF.FOLDER, _T("З файлу…"), self._load_sample, _T("Двійковий дамп (.bin) або текстовий лог")),
                (FIF.DOWNLOAD, _T("Із захоплених"), self._from_capture, _T("Останні байти, що прийшли в порт")),
                (FIF.SEARCH, _T("Автопідбір формату"), self._autodetect,
                 _T("Знайти sync, довжину, тип, CRC і поля за байтами з прикладу"))):
            b = PushButton(icon, title)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            tb.addWidget(b)
            if title == _T("Із захоплених"):
                b.setEnabled(self._capture is not None)
        tb.addStretch(1)
        lay.addLayout(tb)
        self.test_out = QTextBrowser()
        self.test_out.setFont(mono_font(9))
        self.test_out.setOpenLinks(False)
        lay.addWidget(self.test_out, 1)
        return w

    def _builder_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel(_T("Тип повідомлення:")))
        self.b_type = QComboBox()
        self.b_type.setMinimumWidth(180)
        self.b_type.currentIndexChanged.connect(self._builder_fill)
        top.addWidget(self.b_type)
        top.addStretch(1)
        lay.addLayout(top)
        self.b_table = QTableWidget(0, 3)
        self.b_table.setHorizontalHeaderLabels([_T("Поле"), _T("Значення"), _T("Підказка")])
        self.b_table.verticalHeader().setVisible(False)
        self.b_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.b_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.b_table.itemChanged.connect(self._builder_build)
        lay.addWidget(self.b_table, 1)
        self.b_out = QPlainTextEdit()
        self.b_out.setReadOnly(True)
        self.b_out.setFont(mono_font(9.5))
        self.b_out.setMaximumHeight(56)
        lay.addWidget(self.b_out)
        bb = QHBoxLayout()
        for title, fn in ((_T("📋 HEX"), lambda: self._copy(self._built.hex(" ").upper())),
                          (_T("📋 Масив C"), lambda: self._copy("{ " + ", ".join(f"0x{b:02X}" for b in self._built) + " }")),
                          (_T("📋 Python bytes"), lambda: self._copy(repr(self._built))),
                          (_T("⤵ У приклад"), self._built_to_sample)):
            b = PushButton(title)
            b.clicked.connect(fn)
            bb.addWidget(b)
        self.b_send = PushButton(FIF.SEND, _T("Надіслати в порт"))
        self.b_send.setEnabled(self._send is not None)
        self.b_send.setToolTip(_T("Відправити зібраний кадр у відкритий порт Serial-монітора"))
        self.b_send.clicked.connect(lambda: self._send and self._built and self._send(self._built))
        bb.addWidget(self.b_send)
        bb.addStretch(1)
        lay.addLayout(bb)
        self._built = b""
        return w

    def _code_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        self.c_lang = _combo([("c", _T("C (заголовок: структури, CRC, перевірка)")), ("py", _T("Python (модуль: Reader, parse, check)"))])
        self.c_lang.currentIndexChanged.connect(self._gen_code)
        top.addWidget(self.c_lang)
        for title, fn in ((_T("📋 Копіювати"), lambda: self._copy(self.code.toPlainText())), (_T("💾 Зберегти…"), self._save_code)):
            b = PushButton(title)
            b.clicked.connect(fn)
            top.addWidget(b)
        top.addStretch(1)
        lay.addLayout(top)
        self.code = QPlainTextEdit()
        self.code.setReadOnly(True)
        self.code.setFont(mono_font(9.5))
        self.code.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        lay.addWidget(self.code, 1)
        return w

    # ------------------------------ список ------------------------------
    def _select(self, row):
        if self._cur >= 0 and self._cur < len(self.specs):
            self.specs[self._cur] = self._collect(self.specs[self._cur])
            self.list.item(self._cur).setText(self.specs[self._cur]["name"])
        self._cur = row
        if 0 <= row < len(self.specs):
            self._load(self.specs[row])
        self.form.setEnabled(0 <= row < len(self.specs))

    def _append(self, sp):
        self.specs.append(sp)
        self.list.addItem(sp["name"])
        self.list.setCurrentRow(len(self.specs) - 1)

    def _new(self):
        self._append(new_spec(_TF('Протокол {0}', len(self.specs) + 1)))

    def _new_from_data(self):
        data = self._ask_data()
        if data is None:
            return
        cand = self._pick_candidate(data)
        if cand:
            sp = cand["spec"]
            sp["id"] = uuid.uuid4().hex[:10]
            sp["name"] = _TF("Протокол {0} (автопідбір)", len(self.specs) + 1)
            sp["sample"] = data[:512].hex(" ").upper() if sp.get("kind") == "binary" else data[:2000].decode("utf-8", "replace")
            self._append(sp)
            self._test()

    def _dup(self):
        if self._cur < 0:
            return
        sp = copy.deepcopy(self._collect(self.specs[self._cur]))
        sp["id"] = uuid.uuid4().hex[:10]
        sp["name"] += _T(" (копія)")
        self._append(sp)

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
            for sp in items:
                base = new_spec()
                base.update(sp)
                base["id"] = uuid.uuid4().hex[:10]
                self._append(base)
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
        kind = self.e_kind.currentData() or "binary"
        self.kstack.setCurrentIndex(0 if kind == "binary" else 1)
        self.sample.setPlaceholderText(EXAMPLES.get(kind, ""))
        self.l_regex.setVisible(kind == "text")
        self.e_regex.setVisible(kind == "text")
        self.l_sep.setVisible(kind == "csv")
        self.e_sep.setVisible(kind == "csv")
        self.text_help.setText({
            "text": _T("Кожна іменована група (?P<назва>…) стає полем. У таблиці нижче можна задати масштаб, одиниці й "
                       "перелік для полів з тими ж назвами (тип і зсув ігноруються)."),
            "csv": _T("Поля в таблиці — колонки по порядку (тип і зсув ігноруються). Рядки без чисел (заголовок) пропускаються."),
            "kv": _T("Пари «назва=значення» або «назва: значення» в будь-якому порядку. Таблиця — масштаб і одиниці."),
            "json": _T("Вкладені ключі стають «a.b», масиви — «v[0]». Таблиця — масштаб і одиниці для цих назв."),
        }.get(kind, ""))
        for c in (C_TYPE, C_OFF, C_N, C_W, C_CNT, C_FOR, C_END):
            self.ft.setColumnHidden(c, kind != "binary")
        self.fields_lbl.setText(_T("<b>Поля</b>  (зсув від початку кадру, від'ємний — від кінця)") if kind == "binary"
                                else _T("<b>Поля</b>  (назви, масштаб, одиниці)"))
        self._vtimer.start()

    def _framing_changed(self, *_):
        fr = self.e_framing.currentData()
        self.e_delim.setVisible(fr == "delim")
        lm = self.e_lenmode.currentData()
        for w in (self.e_loff, self.e_lsize, self.e_ladd):
            w.setEnabled(lm == "field")
        self.e_fixed.setEnabled(lm == "fixed")
        self._vtimer.start()

    def _load(self, sp):
        self.e_name.setText(sp["name"])
        self.e_kind.setCurrentIndex(max(0, [k for k, _ in KIND_ITEMS].index(sp.get("kind") or "binary")
                                        if (sp.get("kind") or "binary") in dict(KIND_ITEMS) else 0))
        self.e_baud.setText(str(sp.get("baud", 115200)))
        self.e_notes.setText(sp.get("notes", ""))
        self.e_framing.setCurrentIndex(max(0, self.e_framing.findData(sp.get("framing") or "none")))
        self.e_delim.setText(sp.get("delim", "0D 0A"))
        self.e_sync.setText(sp.get("sync", ""))
        self.e_endian.setCurrentIndex(0 if sp.get("endian", "<") == "<" else 1)
        self.e_lenmode.setCurrentIndex(max(0, self.e_lenmode.findData(sp.get("len_mode") or "field")))
        self.e_fixed.setValue(int(sp.get("fixed_len", 16)))
        self.e_loff.setValue(int(sp.get("len_off", 2)))
        self.e_lsize.setValue(max(1, int(sp.get("len_size") or 1)))
        self.e_ladd.setValue(int(sp.get("len_add", 0)))
        self.e_max.setValue(int(sp.get("max_len", 512)))
        self.e_toff.setValue(int(sp.get("type_off", 0)))
        self.e_tsize.setValue(int(sp.get("type_size", 0)))
        self.e_tnames.setPlainText(sp.get("type_names", ""))
        self.e_crc.setCurrentText(_T("немає") if (sp.get("crc") or "") in NO_CRC else sp["crc"])
        self.e_cfrom.setValue(int(sp.get("crc_from", 0)))
        self.e_cend.setCurrentIndex(0 if sp.get("crc_endian", "<") == "<" else 1)
        self.e_regex.setText(sp.get("regex", ""))
        self.e_sep.setText(sp.get("csv_sep", ","))
        self.e_ttype.setText(sp.get("text_type", ""))
        self.e_tpl.setText(sp.get("template", ""))
        self.ft.blockSignals(True)
        self.ft.setRowCount(0)
        for f in sp.get("fields", []):
            self._add_field(f)
        self.ft.blockSignals(False)
        self.sample.setPlainText(sp.get("sample", ""))
        self._kind_changed()
        self._framing_changed()
        self.test_out.clear()
        self._on_tab(self.tabs.currentIndex())

    def _add_field(self, f=None):
        f = f if isinstance(f, dict) else {"name": f"field{self.ft.rowCount() + 1}", "type": "u8",
                                           "off": 0, "scale": 1, "add": 0, "unit": "", "for": "", "n": 0}
        r = self.ft.rowCount()
        self.ft.insertRow(r)
        vals = {C_NAME: f.get("name", ""), C_OFF: f.get("off", 0), C_N: f.get("n", 0), C_W: f.get("width", 1),
                C_CNT: f.get("count", 1), C_SC: f.get("scale", 1), C_ADD: f.get("add", 0), C_UNIT: f.get("unit", ""),
                C_ENUM: f.get("enum", ""), C_FOR: f.get("for", "")}
        for c, v in vals.items():
            self.ft.setItem(r, c, QTableWidgetItem(str(v)))
        cb = QComboBox()
        cb.addItems(list(FIELD_TYPES))
        cb.setCurrentText(f.get("type", "u8"))
        cb.currentIndexChanged.connect(lambda *_: self._vtimer.start())
        self.ft.setCellWidget(r, C_TYPE, cb)
        cb = QComboBox()
        cb.addItem(_T("як кадр"), "")
        cb.addItem("LE", "<")
        cb.addItem("BE", ">")
        cb.setCurrentIndex({"": 0, "<": 1, ">": 2}.get(f.get("endian", ""), 0))
        self.ft.setCellWidget(r, C_END, cb)

    def _del_field(self):
        rows = sorted({i.row() for i in self.ft.selectedIndexes()}, reverse=True)
        for r in rows or [self.ft.rowCount() - 1]:
            if r >= 0:
                self.ft.removeRow(r)
        self._vtimer.start()

    def _field_rows(self):
        return self._collect(self.specs[self._cur])["fields"] if self._cur >= 0 else []

    def _set_fields(self, fields, select=None):
        self.ft.blockSignals(True)
        self.ft.setRowCount(0)
        for f in fields:
            self._add_field(f)
        self.ft.blockSignals(False)
        if select is not None:
            self.ft.selectRow(select)
        self._vtimer.start()

    def _move_field(self, d):
        r = self.ft.currentRow()
        fields = self._field_rows()
        if not (0 <= r < len(fields)) or not (0 <= r + d < len(fields)):
            return
        fields[r], fields[r + d] = fields[r + d], fields[r]
        self._set_fields(fields, r + d)

    def _auto_offsets(self):
        from .custom import field_span
        sp = self._collect(self.specs[self._cur])
        start = len(bytes.fromhex(sp.get("sync") or "")) if _is_hex(sp.get("sync")) else 0
        if sp.get("len_mode") == "field":
            start = max(start, int(sp["len_off"]) + int(sp["len_size"]))
        if sp.get("type_size"):
            start = max(start, int(sp["type_off"]) + int(sp["type_size"]))
        pos = {}
        out = []
        for f in sp["fields"]:
            key = str(f.get("for") or "")
            if int(f.get("off") or 0) < 0:
                out.append(f)
                continue
            if f["type"] == "bits" and out and out[-1]["type"] == "bits" and str(out[-1].get("for") or "") == key:
                f["off"] = out[-1]["off"]
            else:
                f["off"] = pos.get(key, start)
                pos[key] = f["off"] + field_span(f)
            out.append(f)
        self._set_fields(out)

    def _collect(self, base):
        sp = dict(base)

        def num(t, d=0, f=float):
            try:
                return f(t)
            except (TypeError, ValueError):
                return d
        sp.update({
            "name": self.e_name.text().strip() or _T("Без назви"), "kind": self.e_kind.currentData() or "binary",
            "baud": num(self.e_baud.text(), 115200, int), "notes": self.e_notes.text().strip(),
            "framing": self.e_framing.currentData(), "delim": self.e_delim.text().strip(),
            "sync": self.e_sync.text().strip(), "endian": self.e_endian.currentData(),
            "len_mode": self.e_lenmode.currentData(), "fixed_len": self.e_fixed.value(), "len_off": self.e_loff.value(),
            "len_size": self.e_lsize.value(), "len_add": self.e_ladd.value(), "max_len": self.e_max.value(),
            "type_off": self.e_toff.value(), "type_size": self.e_tsize.value(),
            "type_names": self.e_tnames.toPlainText(), "crc": self.e_crc.currentText(),
            "crc_from": self.e_cfrom.value(), "crc_endian": self.e_cend.currentData(),
            "regex": self.e_regex.text(), "csv_sep": self.e_sep.text() or ",", "text_type": self.e_ttype.text().strip(),
            "template": self.e_tpl.text(), "sample": self.sample.toPlainText(),
        })
        fields = []
        for r in range(self.ft.rowCount()):
            def t(c, r=r):
                it = self.ft.item(r, c)
                return it.text().strip() if it else ""
            if not t(C_NAME):
                continue
            f = {"name": t(C_NAME), "type": self.ft.cellWidget(r, C_TYPE).currentText(), "off": num(t(C_OFF), 0, int),
                 "n": num(t(C_N), 0, int), "scale": num(t(C_SC), 1), "add": num(t(C_ADD), 0), "unit": t(C_UNIT),
                 "for": t(C_FOR), "endian": self.ft.cellWidget(r, C_END).currentData()}
            if num(t(C_W), 1, int) != 1:
                f["width"] = num(t(C_W), 1, int)
            if num(t(C_CNT), 1, int) > 1:
                f["count"] = num(t(C_CNT), 1, int)
            if t(C_ENUM):
                f["enum"] = t(C_ENUM)
            fields.append(f)
        sp["fields"] = fields
        return sp

    def _spec_now(self):
        return self._collect(self.specs[self._cur]) if self._cur >= 0 else None

    # ------------------------------ перевірка ------------------------------
    def _validate(self):
        sp = self._spec_now()
        if not sp:
            return []
        issues = validate(sp)
        if not issues:
            self.valid_lbl.setText(f"<span style='color:{color('success')}'>✔ " + _T("Опис без помилок") + "</span>")
        else:
            self.valid_lbl.setText("<br>".join(
                f"<span style='color:{color('danger') if lvl == 'err' else color('warning')}'>{'⛔' if lvl == 'err' else '⚠'} "
                f"{html.escape(m)}</span>" for lvl, m in issues[:8]))
        return issues

    def _test(self):
        sp = self._spec_now()
        if not sp:
            return
        self._validate()
        try:
            msgs, d = test_parse(sp, self.sample.toPlainText())
        except Exception as e:
            self.test_out.setHtml(f"<p style='color:{color('danger')}'>⚠ {html.escape(type(e).__name__)}: {html.escape(str(e))}</p>")
            return
        parts = []
        stat = _TF('кадрів {0}, помилок CRC {1}, пропущено байт {2}', d.ok, d.bad, d.skipped)
        if d.buf:
            stat += _TF(', у буфері чекає {0} Б (неповний кадр?)', len(d.buf))
        parts.append(f"<p><b>{html.escape(stat)}</b></p>")
        if not msgs and d.bad:
            parts.append(f"<p style='color:{color('warning')}'>" + html.escape(_T(
                "Кадр знайдено, але CRC не збігся — перевірте алгоритм, діапазон «з байта» і порядок байтів CRC. "
                "Або натисніть «Автопідбір формату».")) + "</p>")
        elif not msgs:
            parts.append(f"<p style='color:{color('warning')}'>" + html.escape(_T(
                "Жодного кадру — перевірте sync / формат або спробуйте «Автопідбір формату».")) + "</p>")
        for m in msgs[:6]:
            parts.append(self._msg_html(sp, m))
        if len(msgs) > 6:
            parts.append("<p>" + "<br>".join(f"✓ {html.escape(m.type)}: {html.escape(m.summary)}" for m in msgs[6:30]) + "</p>")
        self.test_out.setHtml("".join(parts))

    def _msg_html(self, sp, m):
        if sp.get("kind") != "binary":
            return f"<p>✓ <b>{html.escape(m.type)}</b>: {html.escape(m.summary)}</p>"
        ann = annotate(sp, m.raw)
        colors = {}
        fi = 0
        for a in ann:
            if a[2] == "field":
                colors[a[3]] = FIELD_COLORS[fi % len(FIELD_COLORS)]
                fi += 1
        owner = [None] * len(m.raw)
        for a in ann:
            for i in range(max(0, a[0]), min(len(m.raw), a[1])):
                owner[i] = a
        cells = []
        for i, b in enumerate(m.raw):
            a = owner[i]
            col = ROLE_COLOR.get(a[2]) if a and a[2] != "field" else colors.get(a[3]) if a else None
            tip = html.escape(f"[{i}] {a[3]} = {a[4]}" if a else f"[{i}]")
            style = f"background:{col};color:white;" if col else f"color:{color('text_secondary')};"
            cells.append(f"<span title='{tip}' style='{style}'>&nbsp;{b:02X}</span>")
            if i % 32 == 31:
                cells.append("<br>")
        rows = "".join(
            f"<tr><td style='color:{ROLE_COLOR.get(a[2]) or colors.get(a[3], color('text'))}'>■</td>"
            f"<td>{a[0]}…{a[1] - 1}</td><td><b>{html.escape(a[3])}</b></td><td>{html.escape(a[4])}</td></tr>" for a in ann)
        return (f"<p>✓ <b>{html.escape(m.type)}</b> · {len(m.raw)} B</p><p>{''.join(cells)}</p>"
                f"<table cellspacing=0 cellpadding=3>{rows}</table><hr>")

    def _load_sample(self):
        p, _ = QFileDialog.getOpenFileName(self, _T("Приклад даних"), "", _T("Усі файли (*)"))
        if not p:
            return
        with open(p, "rb") as f:
            data = f.read(65536)
        self._set_sample(data)
        self._test()

    def _set_sample(self, data):
        sp = self._spec_now()
        text = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13)) > 0.92 * max(1, len(data))
        if sp and sp.get("kind") == "binary" and not text:
            self.sample.setPlainText(data[:4096].hex(" ").upper())
        else:
            self.sample.setPlainText(data[:8192].decode("utf-8", "replace") if text else data[:4096].hex(" ").upper())

    def _from_capture(self):
        data = self._capture() if self._capture else b""
        if not data:
            QMessageBox.information(self, _T("Захоплені дані"), _T("У порт ще нічого не прийшло."))
            return
        self._set_sample(data)
        self._test()

    def _ask_data(self):
        data = self._capture() if self._capture else b""
        opts = []
        if data:
            opts.append(_TF("📡 Захоплені з порту ({0} Б)", len(data)))
        opts.append(_T("📂 Файл…"))
        sp = self._spec_now()
        if sp and self.sample.toPlainText().strip():
            opts.insert(0, _T("🧪 Дані з поля «Перевірка»"))
        choice, ok = QInputDialog.getItem(self, _T("Автопідбір формату"), _T("Звідки взяти дані:"), opts, 0, False)
        if not ok:
            return None
        if choice.startswith("🧪"):
            txt = self.sample.toPlainText()
            try:
                return sample_bytes({"kind": "binary"}, txt) if sp.get("kind") == "binary" and _looks_hex(txt) else txt.encode()
            except ValueError:
                return txt.encode()
        if choice.startswith("📡"):
            return data
        p, _ = QFileDialog.getOpenFileName(self, _T("Приклад даних"), "", _T("Усі файли (*)"))
        if not p:
            return None
        with open(p, "rb") as f:
            return f.read(65536)

    def _pick_candidate(self, data):
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            cands = detect(data)
        finally:
            QGuiApplication.restoreOverrideCursor()
        if not cands:
            QMessageBox.information(self, _T("Автопідбір формату"), _T(
                "Не вдалося знайти повторювану структуру. Потрібно хоча б 4–5 кадрів; для бінарних даних — sync, "
                "фіксована довжина, поле довжини або обрамлення COBS/SLIP/HDLC."))
            return None
        items = [f"{c['score'] * 100:.0f}% · " + _TF("кадрів {0}", c["frames"]) + " · " + "; ".join(c["why"]) for c in cands]
        choice, ok = QInputDialog.getItem(self, _T("Автопідбір формату"),
                                          _T("Знайдені варіанти (відсоток — яку частку потоку розібрано):"), items, 0, False)
        return cands[items.index(choice)] if ok else None

    def _autodetect(self):
        if self._cur < 0:
            return
        data = self._ask_data()
        if data is None:
            return
        cand = self._pick_candidate(data)
        if not cand:
            return
        cur = self._collect(self.specs[self._cur])
        sp = cand["spec"]
        sp.update(id=cur["id"], name=cur["name"], notes=cur.get("notes", ""), baud=cur.get("baud", 115200))
        sp["sample"] = data[:512].hex(" ").upper() if sp.get("kind") == "binary" else data[:2000].decode("utf-8", "replace")
        self.specs[self._cur] = sp
        self._load(sp)
        self._test()

    # ------------------------------ конструктор ------------------------------
    def _on_tab(self, i):
        if i == 1:
            self._builder_types()
        elif i == 2:
            self._gen_code()

    def _builder_types(self):
        sp = self._spec_now()
        if not sp:
            return
        cur = self.b_type.currentData()
        self.b_type.blockSignals(True)
        self.b_type.clear()
        names = parse_type_names(sp.get("type_names")) if sp.get("kind") == "binary" and sp.get("type_size") else {}
        if names:
            for k, v in names.items():
                self.b_type.addItem(f"{k} — {v}", k)
        else:
            self.b_type.addItem("—", None)
        if cur is not None:
            self.b_type.setCurrentIndex(max(0, self.b_type.findData(cur)))
        self.b_type.blockSignals(False)
        self._builder_fill()

    def _builder_fill(self):
        sp = self._spec_now()
        if not sp:
            return
        old = {self.b_table.item(r, 0).text(): self.b_table.item(r, 1).text()
               for r in range(self.b_table.rowCount()) if self.b_table.item(r, 0) and self.b_table.item(r, 1)}
        fields = fields_for(sp, self.b_type.currentData()) if sp.get("kind") == "binary" else sp.get("fields", [])
        self.b_table.blockSignals(True)
        self.b_table.setRowCount(len(fields))
        for r, f in enumerate(fields):
            it = QTableWidgetItem(f["name"])
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.b_table.setItem(r, 0, it)
            self.b_table.setItem(r, 1, QTableWidgetItem(old.get(f["name"], "0" if f.get("type") not in ("char", "bytes") else "")))
            hint = f.get("type", "") + (f"[{f['count']}]" if int(f.get("count") or 1) > 1 else "")
            if f.get("enum"):
                hint += "  " + f["enum"]
            if f.get("unit"):
                hint += f"  ({f['unit']})"
            it = QTableWidgetItem(hint)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.b_table.setItem(r, 2, it)
        self.b_table.blockSignals(False)
        self._builder_build()

    def _builder_build(self, *_):
        sp = self._spec_now()
        if not sp:
            return
        vals = {}
        for r in range(self.b_table.rowCount()):
            k, v = self.b_table.item(r, 0), self.b_table.item(r, 1)
            if k and v:
                vals[k.text()] = _parse_value(v.text())
        try:
            self._built = encode_frame(sp, self.b_type.currentData(), vals)
        except Exception as e:
            self._built = b""
            self.b_out.setPlainText(f"⚠ {type(e).__name__}: {e}")
            return
        if sp.get("kind") == "binary":
            self.b_out.setPlainText(_TF("{0} Б:  ", len(self._built)) + self._built.hex(" ").upper())
        else:
            self.b_out.setPlainText(self._built.decode("utf-8", "replace"))

    def _built_to_sample(self):
        if not self._built:
            return
        sp = self._spec_now()
        cur = self.sample.toPlainText().rstrip()
        add = self._built.hex(" ").upper() if sp.get("kind") == "binary" else self._built.decode("utf-8", "replace").rstrip()
        self.sample.setPlainText((cur + "\n" if cur else "") + add)
        self.tabs.setCurrentIndex(0)
        self._test()

    # ------------------------------ код ------------------------------
    def _gen_code(self, *_):
        sp = self._spec_now()
        if not sp:
            return
        try:
            self.code.setPlainText(codegen_c(sp) if self.c_lang.currentData() == "c" else codegen_py(sp))
        except Exception as e:
            self.code.setPlainText(f"/* ⚠ {type(e).__name__}: {e} */")

    def _save_code(self):
        sp = self._spec_now()
        if not sp:
            return
        from .custom import _ident
        ext = "h" if self.c_lang.currentData() == "c" else "py"
        p, _ = QFileDialog.getSaveFileName(self, _T("Зберегти код"), f"{_ident(sp['name'])}.{ext}")
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write(self.code.toPlainText())

    def _copy(self, text):
        if text:
            QGuiApplication.clipboard().setText(text)

    def _accept(self):
        if 0 <= self._cur < len(self.specs):
            self.specs[self._cur] = self._collect(self.specs[self._cur])
            errs = [m for lvl, m in validate(self.specs[self._cur]) if lvl == "err"]
            if errs and QMessageBox.question(
                    self, _T("Помилки в описі"), _T("В описі є помилки:\n\n") + "\n".join("• " + e for e in errs[:6])
                    + _T("\n\nВсе одно зберегти?")) != QMessageBox.StandardButton.Yes:
                return
            self.chosen = self.specs[self._cur]["id"]
        settings.put(serial_custom_protocols=self.specs)
        self.accept()


def _is_hex(s):
    try:
        bytes.fromhex(s or "")
        return True
    except ValueError:
        return False


def _looks_hex(text):
    import re
    t = re.sub(r"0[xX]|[\s,;:]", "", text)
    return bool(t) and bool(re.fullmatch(r"[0-9a-fA-F]+", t))
