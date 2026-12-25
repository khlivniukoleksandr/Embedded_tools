"""Вкладка «Протокол» Serial-монітора: вибір протоколу, панель візуалізації, інспектор повідомлень, журнал."""
from core.i18n import _T, _TF
import csv
import time
from .. import timefmt
from collections import deque

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QMessageBox, QPlainTextEdit, QScrollArea, QSplitter, QStackedWidget, QTableWidget,
                             QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, LineEdit, PushButton, StrongBodyLabel,
                            TransparentPushButton, TransparentToolButton)
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.ui import EmptyState, StatusBadge, kind_color, mono_font, set_secondary, theme_icon
from . import PROTOCOLS
from .custom import CustomDecoder
from .views import CanView, GenericView, GnssView, MavlinkView, ModbusView, RcView

PARITY_NAME = {"N": "8N", "E": "8E", "O": "8O"}


def _protocol_items():
    """(назва, опис) підтримуваних протоколів для порожнього стану вкладки."""
    return [
        ("NMEA / GNSS", _T("GPS-модулі: координати, супутники, точність, трек")),
        ("CRSF", _T("ExpressLRS / Crossfire: канали, стіки, якість зв'язку, телеметрія")),
        ("MAVLink", _T("ArduPilot / PX4: режим, орієнтація, батарея, GPS, повідомлення")),
        ("SBUS / iBUS", _T("канали приймачів RC")),
        ("MSP", _T("Betaflight / INAV: режим, батарея, орієнтація, канали")),
        ("SmartPort", _T("телеметрія FrSky: напруга, банки, RSSI, GPS")),
        ("Modbus RTU", _T("аналізатор шини RS-485: транзакції й карта регістрів")),
        ("CAN (SLCAN)", _T("кадри шини через CANable/USBtin: ID, частоти, зміни байтів")),
        ("rosserial, Dynamixel 2.0", _T("роботи: теми ROS на Arduino/STM32, сервоприводи ROBOTIS")),
        (_T("Інші"), _T("Modbus ASCII, AT-команди (модеми), JSON Lines, MIDI, лідари TFmini, PMS5003, RTCM 3")),
        (_T("Власні"), _T("опишіть формат свого пакета, і він розбиратиметься так само")),
    ]


def _protocols_overview():
    """Порожній стан «протокол не вибрано»: заклик + сітка підтримуваних протоколів у два стовпці."""
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 8, 0, 8)
    lay.setSpacing(12)
    head = EmptyState(FIF.APPLICATION, _T("Оберіть протокол угорі"),
                      _T("Дані з порту буде розібрано й показано тут. Термінал і графік працюють паралельно."))
    head.layout().setContentsMargins(16, 8, 16, 0)
    lay.addWidget(head)
    grid = QGridLayout()
    grid.setHorizontalSpacing(24)
    grid.setVerticalSpacing(6)
    for i, (name, desc) in enumerate(_protocol_items()):
        cell = QVBoxLayout()
        cell.setSpacing(0)
        cell.addWidget(StrongBodyLabel(name))
        d = set_secondary(CaptionLabel(desc))
        d.setWordWrap(True)
        cell.addWidget(d)
        grid.addLayout(cell, i // 2, i % 2, Qt.AlignmentFlag.AlignTop)
    row = QHBoxLayout()
    row.addStretch(1)
    holder = QWidget()
    holder.setMaximumWidth(760)
    holder.setLayout(grid)
    row.addWidget(holder, 3)
    row.addStretch(1)
    lay.addLayout(row)
    lay.addStretch(1)
    return box


class ProtocolPage(QWidget):
    send_bytes = pyqtSignal(bytes, str)
    apply_port = pyqtSignal(dict)
    plot_samples = pyqtSignal(list)          # [(назва, значення)] → вкладка «Графік»

    def __init__(self, parent=None):
        super().__init__(parent)
        self.dec = None
        self.log = deque(maxlen=5000)
        self.listeners = []          # функції(list[Msg]) — тригери Serial-монітора, міст у ROS 2
        self._log_shown = 0
        self._dirty_types = self._dirty_log = False
        self.paused = False
        self._capture = bytearray()
        self._file_mode = False
        self._filling = False
        self.plot_keys = set()               # {(тип, поле, індекс|None)}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(BodyLabel(_T("Протокол:")))
        self.combo = ComboBox()
        self.combo.setMinimumWidth(240)
        self._fill_combo()
        self.combo.currentIndexChanged.connect(self._on_proto)
        top.addWidget(self.combo)
        b = PushButton(FIF.DEVELOPER_TOOLS, _T("Власні…"))
        b.setToolTip(_T("Описати свій бінарний або текстовий протокол: sync, довжина, тип, поля, CRC"))
        b.clicked.connect(self._edit_custom)
        top.addWidget(b)
        self.chk_poll = CheckBox(_T("Опитування"))
        self.chk_poll.setToolTip(_T("Протокол «запит-відповідь» (MSP): періодично надсилати запити телеметрії"))
        self.chk_poll.toggled.connect(self._toggle_poll)
        self.chk_poll.setVisible(False)
        top.addWidget(self.chk_poll)
        self.btn_port = PushButton(FIF.SETTING, _T("Порт"))
        self.btn_port.setToolTip(_T("Виставити рекомендовану для протоколу швидкість/парність/стоп-біти й перепідключитись"))
        self.btn_port.clicked.connect(self._apply_port)
        top.addWidget(self.btn_port)
        self.btn_pause = PushButton(FIF.PAUSE, _T("Пауза"))
        self.btn_pause.setCheckable(True)
        self.btn_pause.toggled.connect(self._pause)
        top.addWidget(self.btn_pause)
        b = TransparentToolButton(FIF.BROOM)
        b.setToolTip(_T("Скинути лічильники й журнал"))
        b.clicked.connect(self.reset)
        top.addWidget(b)
        b = TransparentPushButton(FIF.FOLDER, _T("Файл…"))
        b.setToolTip(_T("Декодувати файл: розібрати збережений бінарний запис (.bin з Serial-монітора, .ubx, .tlog…)"))
        b.clicked.connect(self._open_file)
        top.addWidget(b)
        b = TransparentPushButton(FIF.SAVE, "CSV")
        b.setToolTip(_T("Зберегти журнал розібраних повідомлень"))
        b.clicked.connect(self._export_csv)
        top.addWidget(b)
        top.addStretch(1)
        self.chip = StatusBadge(_T("вимкнено"), "neutral")
        top.addWidget(self.chip)
        lay.addLayout(top)
        self.hint = set_secondary(CaptionLabel(""))
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.stack = QStackedWidget()
        self.stack.addWidget(_protocols_overview())
        self.views = {"gnss": GnssView(), "rc": RcView(), "mavlink": MavlinkView(), "modbus": ModbusView(),
                      "generic": GenericView(), "can": CanView()}
        for v in self.views.values():
            self.stack.addWidget(v)
            v.send.connect(self.send_bytes)
        # панелі протоколів високі (RC, MAVLink) — прокрутка, щоб сторінка вміщалась у 1366×768
        stack_scroll = QScrollArea()
        stack_scroll.setWidgetResizable(True)
        stack_scroll.setFrameShape(QFrame.Shape.NoFrame)
        stack_scroll.setWidget(self.stack)
        self.tabs.addTab(stack_scroll, theme_icon(FIF.PIE_SINGLE), _T("Панель"))
        self.tabs.addTab(self._build_inspector(), theme_icon(FIF.SEARCH), _T("Повідомлення"))
        self.tabs.addTab(self._build_log(), theme_icon(FIF.DOCUMENT), _T("Журнал"))
        lay.addWidget(self.tabs, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()
        self._hb_timer = QTimer(self)
        self._hb_timer.setInterval(1000)
        self._hb_timer.timeout.connect(self._gcs_heartbeat)
        self.views["mavlink"].chk_hb.toggled.connect(lambda on: self._hb_timer.start() if on else self._hb_timer.stop())
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll)

        last = settings.get("serial_protocol")
        if last:
            i = self.combo.findData(last)
            if i > 0:
                self.combo.setCurrentIndex(i)

    # ------------------------------ UI ------------------------------
    def _build_inspector(self):
        w = QSplitter(Qt.Orientation.Horizontal)
        self.types = QTableWidget(0, 4)
        self.types.setHorizontalHeaderLabels([_T("Тип"), _T("К-сть"), _T("Гц"), _T("Останнє")])
        self.types.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.types.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.types.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.types.verticalHeader().setVisible(False)
        self.types.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.types.horizontalHeader().setStretchLastSection(True)
        self.types.itemSelectionChanged.connect(self._show_fields)
        w.addWidget(self.types)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.fields_title = StrongBodyLabel(_T("Оберіть тип повідомлення зліва"))
        rl.addWidget(self.fields_title)
        self.fields = QTreeWidget()
        self.fields.setHeaderLabels([_T("Поле"), _T("Значення")])
        self.fields.setToolTip(_T("Галочка біля числового поля — показувати його на вкладці «Графік»"))
        self.fields.itemChanged.connect(self._on_field_check)
        self.fields.setColumnWidth(0, 220)
        self.fields.setFont(mono_font(9.5))
        rl.addWidget(self.fields, 1)
        self.raw = set_secondary(CaptionLabel(""))
        self.raw.setFont(mono_font(9))
        self.raw.setWordWrap(True)
        self.raw.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.raw.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.raw.customContextMenuRequested.connect(self._raw_menu)
        self.raw.setToolTip(_T("Права кнопка — скопіювати кадр (HEX, C-масив, Python…) або надіслати його знову"))
        rl.addWidget(self.raw)
        w.addWidget(right)
        w.setSizes([480, 520])
        return w

    def _raw_menu(self, pos):
        data = getattr(self, "_raw_bytes", b"")
        if not data:
            return
        from PyQt6.QtWidgets import QMenu
        from .. import bytefmt
        m = QMenu(self)
        bytefmt.fill_menu(m, [data], send=lambda f: self.send_bytes.emit(f, _T("кадр знову")))
        m.exec(self.raw.mapToGlobal(pos))

    def _build_log(self):
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 4, 0, 0)
        r = QHBoxLayout()
        self.log_filter = LineEdit()
        self.log_filter.setPlaceholderText(_T("Фільтр: тип або текст (наприклад GGA, STATUSTEXT, slave 3)…"))
        self.log_filter.textChanged.connect(self._rerender_log)
        r.addWidget(self.log_filter, 1)
        self.chk_skip_fast = CheckBox(_T("Приховати часті (>20 Гц)"))
        self.chk_skip_fast.setChecked(True)
        self.chk_skip_fast.setToolTip(_T("Канали RC і орієнтація приходять сотні разів за секунду й засмічують журнал"))
        self.chk_skip_fast.toggled.connect(self._rerender_log)
        r.addWidget(self.chk_skip_fast)
        self.chk_hex = CheckBox(_T("HEX кадру"))
        self.chk_hex.toggled.connect(self._rerender_log)
        r.addWidget(self.chk_hex)
        l.addLayout(r)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(mono_font(9.5))
        self.log_view.setMaximumBlockCount(3000)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        l.addWidget(self.log_view, 1)
        return w

    # ------------------------------ логіка ------------------------------
    def _fill_combo(self, select=None):
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItem(_T("— вимкнено —"), userData=None)
        for c in PROTOCOLS:
            self.combo.addItem(c.title, userData=c.key)
        for sp in settings.get("serial_custom_protocols") or []:
            self.combo.addItem("🛠 " + sp["name"], userData="custom:" + sp["id"])
        if select:
            i = self.combo.findData(select)
            self.combo.setCurrentIndex(max(0, i))
        self.combo.blockSignals(False)

    def _make_decoder(self, key):
        if key.startswith("custom:"):
            sp = next((x for x in settings.get("serial_custom_protocols") or [] if "custom:" + x["id"] == key), None)
            return CustomDecoder(sp) if sp else None
        cls = next((c for c in PROTOCOLS if c.key == key), None)
        return cls() if cls else None

    def _on_proto(self, *_):
        key = self.combo.currentData()
        self.dec = None
        self._poll_timer.stop()
        self.log.clear()
        self.log_view.clear()
        self._log_shown = 0
        self.types.setRowCount(0)
        self.fields.clear()
        self.plot_keys.clear()
        dec = self._make_decoder(key) if key else None
        if dec is None:
            self.stack.setCurrentIndex(0)
            self.hint.setText("")
            self.chip.set(_T("вимкнено"), "dim")
            self.btn_port.setEnabled(False)
            self.chk_poll.setVisible(False)
            settings.put(serial_protocol="")
            return
        self.dec = dec
        settings.put(serial_protocol=key)
        p = dec.port
        self.btn_port.setEnabled(bool(p))
        self.btn_port.setText(_TF('Порт: {0} {1}{2}', p['baud'], f"{p.get('bits', 8)}{p['parity']}", p['stop']) if p else _T("Порт"))
        self.hint.setText(dec.hint)
        self.chk_poll.setVisible(hasattr(dec, "poll"))
        if self.chk_poll.isChecked() and hasattr(dec, "poll"):
            self._toggle_poll(True)
        view = self.views[dec.view]
        view.set_decoder(dec)
        self.stack.setCurrentWidget(view)
        self.chip.set(_T("очікування даних…"), "warn")

    def _toggle_poll(self, on):
        if on and self.dec is not None and hasattr(self.dec, "poll"):
            self._poll_timer.start(getattr(self.dec, "poll_interval", 200))
        else:
            self._poll_timer.stop()

    def _poll(self):
        if self.dec is not None and hasattr(self.dec, "poll") and not self.paused:
            self.send_bytes.emit(self.dec.poll(), "")

    def _edit_custom(self):
        from .custom_editor import CustomProtocolsDialog
        cur = self.combo.currentData()
        dlg = CustomProtocolsDialog(self, current=cur[7:] if cur and cur.startswith("custom:") else None,
                                    send=lambda data: self.send_bytes.emit(data, _T("кадр з конструктора")),
                                    capture=self.captured)
        dlg.exec()
        sel = ("custom:" + dlg.chosen) if dlg.chosen else cur
        self._fill_combo(sel)
        self._on_proto()

    def select_protocol(self, key):
        """Увімкнути декодер ззовні (симулятор / відтворення)."""
        if not key or self.combo.currentData() == key:
            return
        self._fill_combo(key)
        self._on_proto()

    def _apply_port(self):
        if self.dec and self.dec.port:
            self.apply_port.emit(dict(self.dec.port))

    def _pause(self, on):
        self.paused = on
        self.btn_pause.setText(_T("Продовжити") if on else _T("Пауза"))
        self.btn_pause.setIcon(FIF.PLAY if on else FIF.PAUSE)

    def reset(self):
        if self.dec:
            self.dec.reset()
            v = self.views[self.dec.view]
            v.set_decoder(self.dec)
        self.log.clear()
        self.log_view.clear()
        self._log_shown = 0
        self.types.setRowCount(0)
        self.fields.clear()

    def active(self):
        return self.dec is not None

    CAPTURE_MAX = 65536

    def capture(self, data):
        """Кільце останніх прийнятих байтів — для автопідбору формату у «Власні протоколи»."""
        cap = self._capture
        cap += data
        if len(cap) > self.CAPTURE_MAX * 2:
            del cap[:len(cap) - self.CAPTURE_MAX]

    def captured(self):
        return bytes(self._capture[-self.CAPTURE_MAX:])

    def feed(self, data, ts):
        if not self.dec or self.paused:
            return
        self._file_mode = False
        try:
            msgs = self.dec.feed(data, ts)
        except Exception as e:      # декодер не повинен валити монітор
            self.dec.buf.clear()
            self.dec.bad += 1
            msgs = []
            self.hint.setText(_TF('⚠ Помилка декодера: {0}: {1}', type(e).__name__, e))
        if msgs:
            self.log.extend(msgs)
            for cb in self.listeners:
                cb(msgs)
            self._dirty_types = self._dirty_log = True
            if self.plot_keys:
                self._push_plot(msgs)

    def _push_plot(self, msgs):
        pairs = []
        for m in msgs:
            for t, k, i in self.plot_keys:
                if t != m.type or k not in m.fields:
                    continue
                v = m.fields[k]
                if i is not None:
                    v = v[i] if isinstance(v, (list, tuple)) and i < len(v) else None
                if isinstance(v, bool):
                    v = int(v)
                if isinstance(v, (int, float)):
                    pairs.append((f"{t}.{k}" + (f"[{i}]" if i is not None else ""), float(v)))
        if pairs:
            self.plot_samples.emit(pairs)

    def _on_field_check(self, item, col):
        if col != 0 or self._filling:
            return
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if not key:
            return
        key = tuple(key)
        if item.checkState(0) == Qt.CheckState.Checked:
            self.plot_keys.add(key)
        else:
            self.plot_keys.discard(key)

    def _gcs_heartbeat(self):
        if self.dec and self.dec.key == "mavlink":
            self.send_bytes.emit(self.dec.gcs_heartbeat(), "")

    def _refresh(self):
        if not self.dec:
            return
        idle = self.dec.idle(time.time())
        if idle:
            self.log.extend(idle)
            self._dirty_types = self._dirty_log = True
        d = self.dec
        rate = d.rate()
        if d.ok == 0 and d.bad == 0:
            self.chip.set(_T("очікування даних…") if not d.last_rx else _TF('дані йдуть, кадрів не знайдено ({0} Б)', d.skipped), "warn")
        else:
            kind = "ok" if rate > 0 else "warn"
            err = f" · CRC ✗ {d.bad}" if d.bad else ""
            if self._file_mode:
                self.chip.set(_TF('файл: {0} кадрів{1}', d.ok, err), "ok" if not d.bad or d.ok > d.bad * 20 else "warn")
            else:
                self.chip.set(_TF('{0} кадрів · {1:.0f}/с{2}', d.ok, rate, err), kind if not d.bad or d.ok > d.bad * 20 else "warn")
        if not self.isVisible():
            return
        tab = self.tabs.currentIndex()
        if tab == 0:
            self.views[d.view].refresh()
        elif tab == 1 and self._dirty_types:
            self._dirty_types = False
            self._refresh_types()
        elif tab == 2 and self._dirty_log:
            self._dirty_log = False
            self._append_log()

    # ------------------------------ інспектор ------------------------------
    def _refresh_types(self):
        stats = self.dec.stats
        names = sorted(stats)
        sel = self.types.currentRow()
        cur = self.types.item(sel, 0).text() if sel >= 0 and self.types.item(sel, 0) else None
        self.types.setRowCount(len(names))
        now = time.time()
        for r, n in enumerate(names):
            st = stats[n]
            vals = [n, str(st.count), f"{st.rate(now):.1f}", st.last.summary if st.last else ""]
            for c, v in enumerate(vals):
                it = self.types.item(r, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.types.setItem(r, c, it)
                it.setText(v)
                if c == 0 and st.last is not None and not st.last.ok:
                    it.setForeground(QColor(kind_color("err")))
        if cur in names:
            self.types.blockSignals(True)
            self.types.selectRow(names.index(cur))
            self.types.blockSignals(False)
            self._show_fields()

    def _show_fields(self):
        r = self.types.currentRow()
        if r < 0 or not self.dec or not self.types.item(r, 0):
            return
        n = self.types.item(r, 0).text()
        st = self.dec.stats.get(n)
        if not st or not st.last:
            return
        m = st.last
        self.fields_title.setText(f"{n}   ·   {timefmt.hms(m.ts)}" + (_TF('   ·   від {0}', m.src) if m.src else ""))
        expanded = {self.fields.topLevelItem(i).text(0) for i in range(self.fields.topLevelItemCount())
                    if self.fields.topLevelItem(i).isExpanded()}
        self._filling = True
        self.fields.clear()
        unit = {}
        enums = {}
        if self.dec.key == "mavlink":
            from .mavlink import defs, enum_name
            mid = defs()["by_name"].get(n)
            if mid is not None:
                unit = defs()["msgs"][mid]["u"]
                enums = defs()["msgs"][mid]["e"]
        for k, v in m.fields.items():
            if isinstance(v, (list, tuple)):
                it = QTreeWidgetItem([k, f"[{len(v)}]"])
                for i, x in enumerate(v[:64]):
                    ch = QTreeWidgetItem([f"[{i}]", str(x)])
                    self._checkable(ch, (n, k, i), x)
                    it.addChild(ch)
                it.setExpanded(k in expanded or any((n, k, i) in self.plot_keys for i in range(len(v))))
            elif isinstance(v, dict):
                it = QTreeWidgetItem([k, ""])
                for a, b in v.items():
                    it.addChild(QTreeWidgetItem([a, str(b)]))
            else:
                txt = f"{v:.6g}" if isinstance(v, float) else str(v)
                if k in enums:
                    from .mavlink import enum_name
                    nm = enum_name(enums[k], v)
                    if nm:
                        txt += f"   ({nm})"
                if unit.get(k):
                    txt += f"   {unit[k]}"
                it = QTreeWidgetItem([k, txt])
                self._checkable(it, (n, k, None), v)
            self.fields.addTopLevelItem(it)
        self._filling = False
        raw = m.raw
        self._raw_bytes = bytes(raw)
        self.raw.setText(_TF('Кадр {0} Б: ', len(raw)) + raw[:96].hex(" ").upper() + (" …" if len(raw) > 96 else ""))

    def _checkable(self, it, key, v):
        if isinstance(v, (int, float)):
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setData(0, Qt.ItemDataRole.UserRole, list(key))
            it.setCheckState(0, Qt.CheckState.Checked if key in self.plot_keys else Qt.CheckState.Unchecked)

    # ------------------------------ журнал ------------------------------
    def _fmt(self, m):
        t = timefmt.smart(m.ts)
        s = f"{t}  {m.type:<26} {m.summary}"
        if self.chk_hex.isChecked():
            s += "\n" + " " * 14 + m.raw[:64].hex(" ").upper()
        return s

    def _accept(self, m, flt):
        if self.chk_skip_fast.isChecked() and not self._file_mode:
            st = self.dec.stats.get(m.type)
            if st and st.rate() > 20:
                return False
        return not flt or flt in m.type.lower() or flt in m.summary.lower()

    def _append_log(self):
        flt = self.log_filter.text().strip().lower()
        items = list(self.log)
        new = items[self._log_shown:] if self._log_shown <= len(items) else items
        if len(items) == self.log.maxlen:
            new = items[-min(len(items), 400):] if self._log_shown >= len(items) else new
        lines = [self._fmt(m) for m in new if self._accept(m, flt)]
        self._log_shown = len(items)
        if lines:
            sb = self.log_view.verticalScrollBar()
            at_end = sb.value() >= sb.maximum() - 3
            self.log_view.appendPlainText("\n".join(lines[-1500:]))
            if at_end:
                sb.setValue(sb.maximum())

    def _rerender_log(self, *_):
        self.log_view.clear()
        self._log_shown = 0
        if self.dec:
            self._append_log()

    # ------------------------------ файли ------------------------------
    def _open_file(self):
        if not self.dec:
            QMessageBox.information(self, _T("Протокол"), _T("Спершу оберіть протокол."))
            return
        path, _ = QFileDialog.getOpenFileName(self, _T("Бінарний запис"), "", _T("Усі файли (*)"))
        if not path:
            return
        self.decode_file(path)

    def decode_file(self, path):
        self.reset()
        was = self.paused
        self.paused = False
        t0 = time.time()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(4096)
                if not chunk:
                    break
                self.feed(chunk, time.time())
        self.log.extend(self.dec.idle(time.time() + 10))
        # частоти з файлу не мають сенсу (усе «прийшло» за мить)
        self.dec.frame_times.clear()
        if "rc_frames" in self.dec.state:
            self.dec.state["rc_frames"].clear()
        self._file_mode = True
        self.paused = was
        self._dirty_types = self._dirty_log = True
        self.hint.setText(_TF('{0}: розібрано {1} кадрів, помилок CRC {2}, пропущено {3} байт за {4:.1f} с', path, self.dec.ok, self.dec.bad, self.dec.skipped, time.time() - t0))

    def _export_csv(self):
        if not self.log:
            QMessageBox.information(self, "CSV", _T("Журнал порожній."))
            return
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти журнал"), f"{self.dec.key}_{time.strftime('%Y%m%d_%H%M%S')}.csv",
                                              "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["time", "type", "source", "ok", "summary", "fields", "hex"])
            for m in self.log:
                w.writerow([timefmt.full(m.ts),
                            m.type, m.src, int(m.ok), m.summary,
                            "; ".join(f"{k}={v}" for k, v in m.fields.items()), m.raw.hex()])
        QMessageBox.information(self, "CSV", _TF('Збережено {0} повідомлень.', len(self.log)))

    def shutdown(self):
        self._poll_timer.stop()
        self._hb_timer.stop()
        self._timer.stop()
