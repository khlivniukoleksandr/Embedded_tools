"""Сторінка «Налагодження»: підключення через pyOCD/OpenOCD, RTT-консоль, регістри периферії з SVD,
пам'ять і живі змінні з ELF (з графіком), SWO/ITM."""
from core.i18n import _T, _TF
import os
import queue
import socket
import struct
import time
from collections import deque

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QTextCursor
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QListWidget,
                             QListWidgetItem,
                             QMessageBox, QPlainTextEdit, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
                             QSizePolicy, QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, BodyLabel, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PrimaryPushButton, PushButton, ToolButton)

from core.app_settings import settings
from core.charts import LineChart
from core.ui import Card, PageHeader, StatusBadge, copy_text, field, kind_color, mono_font, parse_int, set_secondary
from serial_tools.ports import PortWatcher
from . import backends as be
from . import itm, rtt, svd

ANSI = __import__("re").compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _ti(text, color=None, data=None, editable=False):
    it = QTableWidgetItem(str(text))
    if not editable:
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if color:
        it.setForeground(QColor(color))
    if data is not None:
        it.setData(Qt.ItemDataRole.UserRole, data)
    return it


def _tbl(cols, stretch):
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    h = t.horizontalHeader()
    for i in range(len(cols)):
        h.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if i == stretch
                               else QHeaderView.ResizeMode.ResizeToContents)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(24)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setFont(mono_font(10))
    return t


def elf_variables(path):
    """Глобальні змінні з ELF: [(ім'я, адреса, розмір)]."""
    from elftools.elf.elffile import ELFFile
    out = []
    with open(path, "rb") as f:
        elf = ELFFile(f)
        st = elf.get_section_by_name(".symtab")
        if st is None:
            return out
        for s in st.iter_symbols():
            if s["st_info"]["type"] == "STT_OBJECT" and s["st_size"] and s["st_value"] and s.name:
                out.append((s.name, s["st_value"], s["st_size"]))
    out.sort(key=lambda x: x[0].lower())
    return out


def decode_value(data, typ):
    n = len(data)
    if typ == "float" and n == 4:
        return struct.unpack("<f", data)[0]
    if typ == "double" and n == 8:
        return struct.unpack("<d", data)[0]
    if n in (1, 2, 4, 8):
        return int.from_bytes(data, "little", signed=(typ == "signed"))
    return None


# ============================== робоча нитка ==============================
class DebugWorker(QThread):
    done = pyqtSignal(int, object, str)            # токен, результат, помилка
    rtt_data = pyqtSignal(int, bytes)
    status = pyqtSignal(dict)
    watch_values = pyqtSignal(list)                # [(row, bytes|None)]
    lost = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.q = queue.Queue()
        self.target = None
        self.rtt = None
        self.rtt_channels = []
        self.watches = []                          # [(row, addr, size)]
        self.watch_period = 0.5
        self._stop = False
        self._token = 0

    def submit(self, fn):
        self._token += 1
        self.q.put((self._token, fn))
        if not self.isRunning():
            self.start()
        return self._token

    def run(self):
        last_status = last_watch = 0
        errors = 0
        while not self._stop:
            try:
                token, fn = self.q.get(timeout=0.02)
                try:
                    self.done.emit(token, fn(), "")
                except Exception as e:
                    self.done.emit(token, None, str(e) or type(e).__name__)
            except queue.Empty:
                pass
            if not self.target:
                continue
            now = time.time()
            try:
                if self.rtt:
                    for ch in self.rtt_channels:
                        data = self.rtt.read(ch)
                        if data:
                            self.rtt_data.emit(ch.index, data)
                if self.watches and now - last_watch >= self.watch_period:
                    last_watch = now
                    vals = []
                    for row, addr, size in list(self.watches):
                        try:
                            vals.append((row, self.target.read(addr, size)))
                        except Exception:
                            vals.append((row, None))
                    self.watch_values.emit(vals)
                if now - last_status >= 1.0:
                    last_status = now
                    st = {"state": self.target.state()}
                    if st["state"] == "halted":
                        st.update(self.target.core_regs())
                    self.status.emit(st)
                errors = 0
            except Exception as e:
                errors += 1
                if errors >= 3:
                    self.rtt = None
                    self.lost.emit(str(e) or type(e).__name__)
                    errors = 0
                    time.sleep(0.5)

    def shutdown(self):
        self._stop = True
        self.wait(2000)
        if self.target:
            try:
                self.target.disconnect()
            except Exception:
                pass
            self.target = None


# ============================== сторінка ==============================
class DebugPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.w = DebugWorker()
        self.w.done.connect(self._done)
        self.w.rtt_data.connect(self._rtt_data)
        self.w.status.connect(self._status)
        self.w.watch_values.connect(self._watch_values)
        self.w.lost.connect(self._lost)
        self._cbs = {}
        self.svd_dev = None
        self.series = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        hdr = PageHeader("🐞", _T("Налагодження"),
                         _T("SWD/JTAG через ST-Link, CMSIS-DAP, J-Link (pyOCD) або OpenOCD: RTT-консоль, регістри "
                         "периферії з SVD, пам'ять і живі змінні, SWO/ITM — без IDE"))
        self.chip = StatusBadge(_T("Не підключено"), "neutral")
        hdr.right.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(hdr)
        lay.addWidget(self._build_conn())
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_rtt(), "RTT")
        self.tabs.addTab(self._build_regs(), _T("Регістри (SVD)"))
        self.tabs.addTab(self._build_mem(), _T("Пам'ять і змінні"))
        self.tabs.addTab(self._build_swo(), "SWO / ITM")
        # бажана висота вкладок не роздуває сторінку (інакше на 1366×768 з'являється прокрутка) — лише мінімум
        self.tabs.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        self.tabs.setMinimumHeight(300)
        lay.addWidget(self.tabs, 1)
        self._set_connected(False)

    def _call(self, fn, cb=None, need_target=True):
        if need_target and not self.w.target:
            QMessageBox.information(self, _T("Налагодження"), _T("Спершу підключіться до МК."))
            return
        tok = self.w.submit(fn)
        self._cbs[tok] = cb

    def _done(self, tok, res, err):
        cb = self._cbs.pop(tok, None)
        if err:
            self.chip.set(err[:120], "err")
            self.chip.setToolTip(err)
            return
        if cb:
            cb(res)

    # ------------------------------ підключення ------------------------------
    def _build_conn(self):
        c = Card()
        r = QHBoxLayout()
        self.backend = ComboBox()
        self.backend.addItem("pyOCD", userData="pyocd")
        self.backend.addItem("OpenOCD", userData="openocd")
        self.backend.setCurrentIndex(1 if settings.get("dbg_backend") == "openocd" else 0)
        self.backend.currentIndexChanged.connect(self._backend_changed)
        r.addLayout(field(_T("Бекенд"), self.backend))
        self.probe = ComboBox()
        self.probe.setMinimumWidth(260)
        r.addLayout(field(_T("Програматор"), self.probe), 2)
        b = ToolButton(FIF.SYNC)
        b.setToolTip(_T("Шукати програматори"))
        b.clicked.connect(self.refresh_probes)
        r.addLayout(field(" ", b))
        self.target_cb = EditableComboBox()
        self.target_cb.addItems(["cortex_m"] + be.pyocd_targets())
        self.target_cb.setText(settings.get("dbg_target") or "cortex_m")
        self.target_cb.setMinimumWidth(170)
        r.addLayout(field(_T("Чип (pyOCD target)"), self.target_cb))
        self.freq = ComboBox()
        for t, v in ((_T("4 МГц"), 4_000_000), (_T("1 МГц"), 1_000_000), (_T("10 МГц"), 10_000_000), (_T("100 кГц"), 100_000)):
            self.freq.addItem(t, userData=v)
        r.addLayout(field(_T("Частота SWD"), self.freq))
        self.mode = ComboBox()
        for t, v in ((_T("Під'єднатися (не зупиняти)"), "attach"), (_T("Під скиданням"), "under-reset"),
                     (_T("Зупинити"), "halt")):
            self.mode.addItem(t, userData=v)
        r.addLayout(field(_T("Режим"), self.mode))
        c.body.addLayout(r)
        r = QHBoxLayout()
        self.oo_iface = EditableComboBox()
        self.oo_iface.addItems(["interface/stlink.cfg", "interface/cmsis-dap.cfg", "interface/jlink.cfg",
                                "interface/raspberrypi-swd.cfg"])
        self.oo_iface.setText(settings.get("dbg_oo_iface") or "interface/stlink.cfg")
        r.addLayout(field("OpenOCD interface", self.oo_iface))
        self.oo_target = EditableComboBox()
        self.oo_target.addItems(["target/stm32f1x.cfg", "target/stm32f4x.cfg", "target/stm32g4x.cfg",
                                 "target/stm32h7x.cfg", "target/stm32l4x.cfg", "target/nrf52.cfg", "target/rp2040.cfg"])
        self.oo_target.setText(settings.get("dbg_oo_target") or "target/stm32f1x.cfg")
        r.addLayout(field("OpenOCD target", self.oo_target))
        self.oo_box = [self.oo_iface, self.oo_target]
        self.elf = LineEdit()
        self.elf.setPlaceholderText(_T("ELF прошивки — символи для RTT і змінних (необов'язково)"))
        self.elf.setText(settings.get("dbg_elf") or "")
        self.elf.textChanged.connect(lambda t: settings.put(dbg_elf=t))
        r.addLayout(field("ELF", self.elf), 2)
        b = ToolButton(FIF.FOLDER)
        b.setToolTip(_T("Обрати ELF"))
        b.clicked.connect(self._pick_elf)
        r.addLayout(field(" ", b))
        c.body.addLayout(r)
        r = QHBoxLayout()
        self.btn_conn = PrimaryPushButton(FIF.CONNECT, _T("Підключитися"))
        self.btn_conn.clicked.connect(self.toggle_connect)
        r.addWidget(self.btn_conn)
        self.ctl = []
        for ic, t, fn in ((FIF.PAUSE, "Halt", lambda: self._call(lambda: self.w.target.halt())),
                          (FIF.PLAY, "Resume", lambda: self._call(lambda: self.w.target.resume())),
                          (FIF.UPDATE, "Reset", lambda: self._call(lambda: self.w.target.reset(False))),
                          (FIF.UPDATE, "Reset + Halt", lambda: self._call(lambda: self.w.target.reset(True)))):
            b = PushButton(ic, t)
            b.clicked.connect(fn)
            r.addWidget(b)
            self.ctl.append(b)
        r.addStretch(1)
        self.core_lbl = set_secondary(CaptionLabel(""))
        self.core_lbl.setFont(mono_font(10))
        r.addWidget(self.core_lbl)
        c.body.addLayout(r)
        self._backend_changed()
        QTimer.singleShot(300, self.refresh_probes)
        return c

    def _pick_elf(self):
        p, _ = QFileDialog.getOpenFileName(self, _T("ELF прошивки"), os.path.dirname(self.elf.text()), _T("ELF (*.elf);;Усі (*)"))
        if p:
            self.elf.setText(p)

    def _backend_changed(self, *_):
        oo = self.backend.currentData() == "openocd"
        for w in self.oo_box:
            w.setEnabled(oo)
        self.probe.setEnabled(not oo)
        self.target_cb.setEnabled(not oo)
        settings.put(dbg_backend=self.backend.currentData())

    def refresh_probes(self):
        self.probe.clear()
        try:
            probes = be.pyocd_probes()
        except be.DebugError as e:
            self.probe.addItem(f"— {e} —", userData=None)
            return
        for uid, desc in probes:
            self.probe.addItem(desc, userData=uid)
        if not probes:
            self.probe.addItem(_T("— програматор не знайдено —"), userData=None)

    def toggle_connect(self):
        if self.w.target:
            self._call(self._disconnect_fn, lambda _: self._set_connected(False))
            return
        if self.backend.currentData() == "pyocd":
            uid = self.probe.currentData()
            if uid is None:
                self.refresh_probes()
                uid = self.probe.currentData()
                if uid is None:
                    QMessageBox.information(self, _T("Налагодження"), _T("Програматор не знайдено. Підключіть ST-Link / "
                                                                   "CMSIS-DAP / J-Link і перевірте права на сторінці "
                                                                   "«USB і доступ»."))
                    return
            settings.put(dbg_target=self.target_cb.text().strip())
            t = be.PyOcdTarget(uid, self.target_cb.text().strip() or "cortex_m", self.freq.currentData(),
                               self.mode.currentData())
        else:
            settings.put(dbg_oo_iface=self.oo_iface.text(), dbg_oo_target=self.oo_target.text())
            t = be.OpenOcdTarget(interface_cfg=self.oo_iface.text().strip(), target_cfg=self.oo_target.text().strip())
        self.chip.set(_T("Підключення…"), "info")

        def fn():
            t.connect()
            self.w.target = t
            return t.name
        self._call(fn, lambda name: self._set_connected(True, name), need_target=False)

    def _disconnect_fn(self):
        self.w.rtt = None
        self.w.watches = []
        t, self.w.target = self.w.target, None
        if t:
            t.disconnect()

    def connect_target(self, target):
        """Для тестів і зовнішніх викликів: підключити готовий Target."""
        def fn():
            target.connect()
            self.w.target = target
            return target.name
        self._call(fn, lambda name: self._set_connected(True, name), need_target=False)

    def _set_connected(self, ok, name=""):
        self.btn_conn.setText(_T("Відключитися") if ok else _T("Підключитися"))
        self.btn_conn.setIcon(FIF.CLOSE if ok else FIF.CONNECT)
        for b in self.ctl:
            b.setEnabled(ok)
        self.chip.set(name if ok else _T("Не підключено"), "ok" if ok else "dim")
        if not ok:
            self.core_lbl.setText("")
            self.rtt_btn.setText(_T("Старт RTT"))
            self.rtt_btn.setIcon(FIF.PLAY)

    def _status(self, st):
        s = st.get("state", "?")
        txt = _TF('стан: {0}', s)
        if "pc" in st:
            txt += f"   PC 0x{st['pc']:08X}   SP 0x{st.get('sp', 0):08X}   LR 0x{st.get('lr', 0):08X}"
        self.core_lbl.setText(txt)

    def _lost(self, err):
        self.chip.set(_TF("Зв'язок втрачено: {0}", err[:80]), "warn")

    # ------------------------------ RTT ------------------------------
    def _build_rtt(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.rtt_start = LineEdit()
        self.rtt_start.setText(settings.get("rtt_ram_start") or "0x20000000")
        self.rtt_start.setFixedWidth(130)
        r.addLayout(field(_T("Пошук у RAM з"), self.rtt_start))
        self.rtt_size = LineEdit()
        self.rtt_size.setText(settings.get("rtt_ram_size") or "0x10000")
        self.rtt_size.setFixedWidth(110)
        r.addLayout(field(_T("розмір"), self.rtt_size))
        self.rtt_addr = LineEdit()
        self.rtt_addr.setPlaceholderText(_T("або адреса _SEGGER_RTT (з ELF — автоматично)"))
        r.addLayout(field(_T("Адреса блоку"), self.rtt_addr), 1)
        self.rtt_btn = PrimaryPushButton(FIF.PLAY, _T("Старт RTT"))
        self.rtt_btn.clicked.connect(self.toggle_rtt)
        r.addLayout(field(" ", self.rtt_btn))
        self.rtt_info = StatusBadge(_T("RTT не запущено"), "neutral")
        r.addLayout(field(" ", self.rtt_info))
        lay.addLayout(r)
        self.rtt_out = QPlainTextEdit()
        self.rtt_out.setReadOnly(True)
        self.rtt_out.setFont(mono_font(10))
        self.rtt_out.setMaximumBlockCount(20000)
        self.rtt_out.setPlaceholderText(_T("Вивід RTT з'явиться тут: підключіться до МК і натисніть «Старт RTT»."))
        lay.addWidget(self.rtt_out, 1)
        r = QHBoxLayout()
        self.rtt_in = LineEdit()
        self.rtt_in.setPlaceholderText(_T("Надіслати в down-канал 0 (Enter)"))
        self.rtt_in.returnPressed.connect(self._rtt_send)
        r.addWidget(self.rtt_in, 1)
        self.rtt_eol = ComboBox()
        self.rtt_eol.addItems(["\\n", "\\r\\n", _T("без")])
        r.addWidget(self.rtt_eol)
        b = ToolButton(FIF.BROOM)
        b.setToolTip(_T("Очистити"))
        b.clicked.connect(self.rtt_out.clear)
        r.addWidget(b)
        b = ToolButton(FIF.SAVE)
        b.setToolTip(_T("Зберегти лог"))
        b.clicked.connect(self._rtt_save)
        r.addWidget(b)
        lay.addLayout(r)
        return w

    def _elf_symbol(self, name):
        p = self.elf.text().strip()
        if not p or not os.path.isfile(p):
            return None
        try:
            for n, a, _s in elf_variables(p):
                if n == name:
                    return a
        except Exception:
            pass
        return None

    def toggle_rtt(self):
        if self.w.rtt:
            self.w.rtt = None
            self.rtt_btn.setText(_T("Старт RTT"))
            self.rtt_btn.setIcon(FIF.PLAY)
            self.rtt_info.set(_T("Зупинено"), "dim")
            return
        addr = parse_int(self.rtt_addr.text()) if self.rtt_addr.text().strip() else self._elf_symbol("_SEGGER_RTT")
        start, size = parse_int(self.rtt_start.text(), 0x20000000), parse_int(self.rtt_size.text(), 0x10000)
        settings.put(rtt_ram_start=self.rtt_start.text(), rtt_ram_size=self.rtt_size.text())

        def fn():
            a = addr if addr is not None else rtt.find_cb(self.w.target, start, size)
            r = rtt.Rtt(self.w.target, a)
            self.w.rtt_channels = r.up
            self.w.rtt = r
            return a, r
        self._call(fn, self._rtt_started)

    def _rtt_started(self, res):
        a, r = res
        names = ", ".join(f"{c.index}:{c.name or '—'}({c.size})" for c in r.up)
        self.rtt_info.set(_TF('блок 0x{0:08X} · up {1} · down {2}', a, names, len(r.down)), "ok")
        self.rtt_btn.setText(_T("Стоп RTT"))
        self.rtt_btn.setIcon(FIF.CLOSE)
        if not self.rtt_addr.text().strip():
            self.rtt_addr.setText(f"0x{a:08X}")

    def _rtt_data(self, ch, data):
        text = ANSI.sub("", data.decode("utf-8", "replace"))
        if ch:
            text = "".join(f"[{ch}] {ln}\n" for ln in text.splitlines())
        cur = self.rtt_out.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.insertText(text)
        self.rtt_out.setTextCursor(cur)
        self.rtt_out.ensureCursorVisible()

    def _rtt_send(self):
        r = self.w.rtt
        if not r or not r.down:
            QMessageBox.information(self, "RTT", _T("RTT не запущено або в прошивці немає down-каналів."))
            return
        eol = {"\\n": "\n", "\\r\\n": "\r\n"}.get(self.rtt_eol.currentText(), "")
        data = (self.rtt_in.text() + eol).encode()
        self._call(lambda: r.write(r.down[0], data),
                   lambda n: n < len(data) and self.chip.set(_TF('RTT: надіслано {0} з {1} Б (буфер повний)', n, len(data)),
                                                             "warn"))
        self.rtt_in.clear()

    def _rtt_save(self):
        p, _ = QFileDialog.getSaveFileName(self, _T("Зберегти RTT-лог"), "rtt.log", _T("Лог (*.log *.txt)"))
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write(self.rtt_out.toPlainText())

    # ------------------------------ регістри SVD ------------------------------
    def _build_regs(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.svd_combo = ComboBox()
        self.svd_combo.addItem(_T("— оберіть SVD —"), userData=None)
        for n in svd.builtin_list():
            self.svd_combo.addItem(n[:-4], userData=("builtin", n))
        self.svd_combo.setMinimumWidth(240)
        self.svd_combo.currentIndexChanged.connect(self._svd_selected)
        r.addLayout(field(_T("Опис чипа (SVD)"), self.svd_combo))
        b = PushButton(FIF.FOLDER, _T("Файл SVD…"))
        b.setToolTip(_T("Зі STM32CubeIDE, Keil-пака або github.com/cmsis-svd/cmsis-svd-data"))
        b.clicked.connect(self._svd_open)
        r.addLayout(field(" ", b))
        self.svd_info = set_secondary(CaptionLabel(""))
        r.addLayout(field(" ", self.svd_info), 1)
        self.chk_write = CheckBox(_T("Дозволити запис"))
        self.chk_write.setToolTip(_T("Зміна регістрів периферії на живому МК може його «покласти» — вмикайте свідомо"))
        r.addLayout(field(" ", self.chk_write))
        lay.addLayout(r)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.per_filter = LineEdit()
        self.per_filter.setPlaceholderText(_T("Фільтр периферії"))
        self.per_filter.textChanged.connect(self._fill_peripherals)
        ll.addWidget(self.per_filter)
        self.per_list = QListWidget()
        self.per_list.currentTextChanged.connect(self._per_selected)
        ll.addWidget(self.per_list, 1)
        split.addWidget(left)
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(6, 0, 0, 0)
        r = QHBoxLayout()
        b = PrimaryPushButton(FIF.VIEW, _T("Прочитати периферію"))
        b.clicked.connect(self._read_peripheral)
        r.addWidget(b)
        self.reg_auto = CheckBox(_T("Оновлювати щосекунди"))
        self.reg_auto.toggled.connect(lambda v: self._reg_timer.start() if v else self._reg_timer.stop())
        r.addWidget(self.reg_auto)
        r.addStretch(1)
        ml.addLayout(r)
        self.reg_tbl = _tbl([_T("Регістр"), _T("Адреса"), _T("Значення"), _T("Опис")], 3)
        self.reg_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.reg_tbl.itemSelectionChanged.connect(self._reg_selected)
        ml.addWidget(self.reg_tbl, 3)
        self.field_tbl = _tbl([_T("Поле"), _T("Біти"), _T("Значення"), _T("Значення означає / опис")], 3)
        self.field_tbl.itemChanged.connect(self._field_edited)
        ml.addWidget(self.field_tbl, 2)
        split.addWidget(mid)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 4)
        lay.addWidget(split, 1)
        self._reg_timer = QTimer(self)
        self._reg_timer.setInterval(1000)
        self._reg_timer.timeout.connect(lambda: self.w.target and self._read_peripheral())
        self.reg_values = {}
        return w

    def _svd_selected(self, *_):
        d = self.svd_combo.currentData()
        if not d:
            return
        try:
            self.svd_dev = svd.load_builtin(d[1]) if d[0] == "builtin" else svd.load_file(d[1])
        except Exception as e:
            QMessageBox.warning(self, "SVD", _TF('Не вдалося прочитати: {0}', e))
            return
        n = sum(len(p.registers) for p in self.svd_dev["peripherals"])
        parts = [self.svd_dev["name"], self.svd_dev["cpu"], _TF('{0} периферій', len(self.svd_dev['peripherals'])),
                 _TF('{0} регістрів', n)]
        self.svd_info.setText(" · ".join(x for x in parts if x))
        self._fill_peripherals()

    def _svd_open(self):
        p, _ = QFileDialog.getOpenFileName(self, _T("SVD-файл"), "", _T("SVD (*.svd *.xml);;Усі (*)"))
        if p:
            self.svd_combo.addItem(os.path.basename(p), userData=("file", p))
            self.svd_combo.setCurrentIndex(self.svd_combo.count() - 1)

    def _fill_peripherals(self, *_):
        self.per_list.clear()
        if not self.svd_dev:
            return
        q = self.per_filter.text().strip().lower()
        for p in self.svd_dev["peripherals"]:
            if not q or q in p.name.lower() or q in (p.group or "").lower():
                self.per_list.addItem(p.name)

    def _cur_per(self):
        name = self.per_list.currentItem().text() if self.per_list.currentItem() else ""
        return next((p for p in (self.svd_dev or {}).get("peripherals", []) if p.name == name), None)

    def _per_selected(self, *_):
        p = self._cur_per()
        self.reg_tbl.setRowCount(0)
        self.field_tbl.setRowCount(0)
        if not p:
            return
        self.reg_tbl.setRowCount(len(p.registers))
        for i, r in enumerate(p.registers):
            v = self.reg_values.get(r.address)
            self.reg_tbl.setItem(i, 0, _ti(r.name, None, r))
            self.reg_tbl.setItem(i, 1, _ti(f"0x{r.address:08X}"))
            self.reg_tbl.setItem(i, 2, _ti(f"0x{v:0{r.size // 4}X}" if v is not None else "—"))
            self.reg_tbl.setItem(i, 3, _ti(r.description))
        if self.w.target:
            self._read_peripheral()

    def _read_peripheral(self):
        p = self._cur_per()
        if not p or not self.w.target:
            return
        regs = [r for r in p.registers if "read" in r.access or not r.access]

        def fn():
            out = {}
            for r in regs:
                try:
                    out[r.address] = int.from_bytes(self.w.target.read(r.address, r.size // 8), "little")
                except Exception:
                    out[r.address] = None
            return out
        self._call(fn, self._regs_read)

    def _regs_read(self, vals):
        changed = {a for a, v in vals.items() if a in self.reg_values and self.reg_values[a] != v}
        self.reg_values.update({a: v for a, v in vals.items() if v is not None})
        for i in range(self.reg_tbl.rowCount()):
            r = self.reg_tbl.item(i, 0).data(Qt.ItemDataRole.UserRole)
            if r.address in vals:
                v = vals[r.address]
                self.reg_tbl.setItem(i, 2, _ti(f"0x{v:0{r.size // 4}X}" if v is not None else _T("помилка"),
                                               kind_color("warn") if r.address in changed else
                                               kind_color("err") if v is None else None))
        self._reg_selected()

    def _cur_reg(self):
        rows = self.reg_tbl.selectionModel().selectedRows() if self.reg_tbl.selectionModel() else []
        return self.reg_tbl.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole) if rows else None

    def _reg_selected(self):
        r = self._cur_reg()
        self.field_tbl.blockSignals(True)
        self.field_tbl.setRowCount(0)
        if r:
            v = self.reg_values.get(r.address)
            self.field_tbl.setRowCount(len(r.fields))
            for i, f in enumerate(r.fields):
                fv = f.extract(v) if v is not None else None
                bits = f"[{f.offset + f.width - 1}:{f.offset}]" if f.width > 1 else f"[{f.offset}]"
                meaning = f.enums.get(fv, "") if fv is not None else ""
                self.field_tbl.setItem(i, 0, _ti(f.name, None, f))
                self.field_tbl.setItem(i, 1, _ti(bits))
                self.field_tbl.setItem(i, 2, _ti(("—" if fv is None else hex(fv) if f.width > 3 else str(fv)),
                                                 None, None, editable="write" in (f.access or r.access)))
                self.field_tbl.setItem(i, 3, _ti(meaning or f.description))
        self.field_tbl.blockSignals(False)

    def _field_edited(self, item):
        if item.column() != 2:
            return
        r = self._cur_reg()
        f = self.field_tbl.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
        if not r or not f:
            return
        new = parse_int(item.text())
        if new is None or not self.chk_write.isChecked() or not self.w.target:
            if not self.chk_write.isChecked():
                self.chip.set(_T("Запис регістрів вимкнено — увімкніть «Дозволити запис»"), "warn")
            self._reg_selected()
            return
        size = r.size // 8

        def fn():
            cur = int.from_bytes(self.w.target.read(r.address, size), "little")
            val = f.insert(cur, new)
            self.w.target.write(r.address, val.to_bytes(size, "little"))
            return {r.address: int.from_bytes(self.w.target.read(r.address, size), "little")}
        self._call(fn, self._regs_read)

    # ------------------------------ пам'ять і змінні ------------------------------
    def _build_mem(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = Card(_T("Пам'ять"))
        r = QHBoxLayout()
        self.mem_addr = LineEdit()
        self.mem_addr.setText("0x20000000")
        self.mem_addr.setPlaceholderText(_T("адреса або ім'я змінної"))
        r.addWidget(self.mem_addr, 1)
        self.mem_len = ComboBox()
        for v in (64, 256, 1024, 4096):
            self.mem_len.addItem(_TF('{0} Б', v), userData=v)
        self.mem_len.setCurrentIndex(1)
        r.addWidget(self.mem_len)
        b = PrimaryPushButton(FIF.VIEW, _T("Читати"))
        b.clicked.connect(self._mem_read)
        r.addWidget(b)
        self.mem_auto = CheckBox(_T("Авто"))
        self.mem_auto.toggled.connect(lambda v: self._mem_timer.start() if v else self._mem_timer.stop())
        r.addWidget(self.mem_auto)
        left.body.addLayout(r)
        self.mem_view = QPlainTextEdit()
        self.mem_view.setReadOnly(True)
        self.mem_view.setFont(mono_font(10))
        left.body.addWidget(self.mem_view, 1)
        r = QHBoxLayout()
        self.mem_waddr = LineEdit()
        self.mem_waddr.setPlaceholderText(_T("адреса"))
        self.mem_waddr.setFixedWidth(130)
        r.addWidget(self.mem_waddr)
        self.mem_wdata = LineEdit()
        self.mem_wdata.setPlaceholderText(_T("байти HEX, напр. 01 00 00 00"))
        r.addWidget(self.mem_wdata, 1)
        b = PushButton(FIF.EDIT, _T("Записати"))
        b.clicked.connect(self._mem_write)
        r.addWidget(b)
        left.body.addLayout(r)
        split.addWidget(left)

        right = Card(_T("Живі змінні (з ELF)"))
        r = QHBoxLayout()
        b = PushButton(FIF.SYNC, _T("Завантажити символи з ELF"))
        b.clicked.connect(self._load_symbols)
        r.addWidget(b)
        self.sym_filter = LineEdit()
        self.sym_filter.setPlaceholderText(_T("пошук змінної"))
        self.sym_filter.textChanged.connect(self._fill_symbols)
        r.addWidget(self.sym_filter, 1)
        right.body.addLayout(r)
        self.sym_list = QListWidget()
        self.sym_list.setMaximumHeight(120)
        self.sym_list.itemDoubleClicked.connect(lambda it: self._add_watch(it.data(Qt.ItemDataRole.UserRole)))
        self.sym_list.setToolTip(_T("Подвійний клік — додати до спостереження"))
        right.body.addWidget(self.sym_list)
        r = QHBoxLayout()
        self.watch_type = ComboBox()
        for t in ("unsigned", "signed", "float", "double", "hex"):
            self.watch_type.addItem(t)
        r.addWidget(BodyLabel(_T("Тип нових:")))
        r.addWidget(self.watch_type)
        self.watch_period = ComboBox()
        for t, v in ((_T("10 Гц"), 0.1), (_T("2 Гц"), 0.5), (_T("1 Гц"), 1.0)):
            self.watch_period.addItem(t, userData=v)
        self.watch_period.setCurrentIndex(1)
        self.watch_period.currentIndexChanged.connect(lambda *_: setattr(self.w, "watch_period",
                                                                         self.watch_period.currentData()))
        r.addWidget(self.watch_period)
        b = ToolButton(FIF.REMOVE)
        b.setToolTip(_T("Прибрати вибрану"))
        b.clicked.connect(self._del_watch)
        r.addWidget(b)
        r.addStretch(1)
        right.body.addLayout(r)
        self.watch_tbl = _tbl([_T("Змінна"), _T("Адреса"), _T("Тип"), _T("Значення")], 3)
        self.watch_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.watch_tbl.itemSelectionChanged.connect(self._redraw_watch)
        right.body.addWidget(self.watch_tbl, 1)
        self.watch_chart = LineChart("—", "", "#a78bfa")
        self.watch_chart.setMinimumHeight(160)
        right.body.addWidget(self.watch_chart)
        split.addWidget(right)
        lay.addWidget(split, 1)
        self._mem_timer = QTimer(self)
        self._mem_timer.setInterval(500)
        self._mem_timer.timeout.connect(lambda: self.w.target and self._mem_read())
        self.symbols = []
        self.watch_rows = []           # [(name, addr, size, type)]
        return w

    def _resolve(self, text):
        v = parse_int(text)
        if v is not None:
            return v
        hit = next((s for s in self.symbols if s[0] == text.strip()), None)
        return hit[1] if hit else None

    def _mem_read(self):
        addr = self._resolve(self.mem_addr.text())
        if addr is None:
            self.mem_view.setPlainText(_T("Невідома адреса / символ"))
            return
        n = self.mem_len.currentData()

        def fn():
            return addr, self.w.target.read(addr, n)
        self._call(fn, self._mem_show)

    def _mem_show(self, res):
        addr, data = res
        lines = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            hx = " ".join(f"{b:02X}" for b in chunk)
            asc = "".join(chr(b) if 32 <= b < 127 else "·" for b in chunk)
            lines.append(f"{addr + i:08X}  {hx:<47}  {asc}")
        sb = self.mem_view.verticalScrollBar().value()
        self.mem_view.setPlainText("\n".join(lines))
        self.mem_view.verticalScrollBar().setValue(sb)

    def _mem_write(self):
        addr = self._resolve(self.mem_waddr.text())
        try:
            data = bytes.fromhex(self.mem_wdata.text().replace(" ", ""))
        except ValueError:
            self.chip.set(_T("Некоректний HEX"), "err")
            return
        if addr is None or not data:
            return
        self._call(lambda: self.w.target.write(addr, data), lambda _: self._mem_read())

    def _load_symbols(self):
        p = self.elf.text().strip()
        if not os.path.isfile(p):
            QMessageBox.information(self, _T("Змінні"), _T("Вкажіть ELF прошивки вгорі сторінки."))
            return
        try:
            self.symbols = elf_variables(p)
        except Exception as e:
            QMessageBox.warning(self, "ELF", str(e))
            return
        self._fill_symbols()

    def _fill_symbols(self, *_):
        q = self.sym_filter.text().strip().lower()
        self.sym_list.clear()
        for s in self.symbols:
            if not q or q in s[0].lower():
                it = QListWidgetItem(_TF('{0}  @0x{1:08X}  ({2} Б)', s[0], s[1], s[2]))
                it.setData(Qt.ItemDataRole.UserRole, s)
                self.sym_list.addItem(it)
                if self.sym_list.count() > 500:
                    break

    def _add_watch(self, sym, typ=None):
        name, addr, size = sym
        typ = typ or self.watch_type.currentText()
        size = min(size, 8) if typ != "hex" else min(size, 32)
        self.watch_rows.append((name, addr, size, typ))
        r = self.watch_tbl.rowCount()
        self.watch_tbl.insertRow(r)
        for c, v in enumerate((name, f"0x{addr:08X}", f"{typ}/{size}", "—")):
            self.watch_tbl.setItem(r, c, _ti(v))
        self.series[name] = deque(maxlen=2000)
        self.w.watches = [(i, a, s) for i, (_n, a, s, _t) in enumerate(self.watch_rows)]

    def _del_watch(self):
        r = self.watch_tbl.currentRow()
        if r < 0:
            return
        self.watch_rows.pop(r)
        self.watch_tbl.removeRow(r)
        self.w.watches = [(i, a, s) for i, (_n, a, s, _t) in enumerate(self.watch_rows)]

    def _watch_values(self, vals):
        now = time.time()
        for row, data in vals:
            if row >= len(self.watch_rows):
                continue
            name, _a, _s, typ = self.watch_rows[row]
            if data is None:
                self.watch_tbl.setItem(row, 3, _ti(_T("помилка читання"), kind_color("err")))
                continue
            if typ == "hex":
                txt = data.hex(" ")
            else:
                v = decode_value(data, typ)
                txt = f"{v:.6g}" if isinstance(v, float) else str(v)
                if v is not None:
                    self.series.setdefault(name, deque(maxlen=2000)).append((now, float(v)))
            self.watch_tbl.setItem(row, 3, _ti(txt))
        self._redraw_watch()

    def _redraw_watch(self):
        r = self.watch_tbl.currentRow()
        if r < 0 or r >= len(self.watch_rows):
            r = 0 if self.watch_rows else -1
        if r < 0:
            return
        name = self.watch_rows[r][0]
        now = time.time()
        self.watch_chart.title = name
        self.watch_chart.set_data(list(self.series.get(name, [])), now - 60, now)

    # ------------------------------ SWO / ITM ------------------------------
    def _build_swo(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.swo_src = ComboBox()
        self.swo_src.addItem("OpenOCD TPIU → TCP", userData="tcp")
        self.swo_src.addItem(_T("USB-UART на піні SWO"), userData="uart")
        self.swo_src.currentIndexChanged.connect(self._swo_src_changed)
        r.addLayout(field(_T("Джерело"), self.swo_src))
        self.swo_host = LineEdit()
        self.swo_host.setText("127.0.0.1:3344")
        r.addLayout(field("TCP", self.swo_host))
        self.swo_port = ComboBox()
        self.swo_port.setMinimumWidth(220)
        for p in PortWatcher.instance().ports:
            self.swo_port.addItem(p.short(), userData=p.device)
        r.addLayout(field(_T("Порт UART"), self.swo_port))
        self.swo_baud = EditableComboBox()
        self.swo_baud.addItems(["2000000", "1000000", "4000000", "115200"])
        self.swo_baud.setText("2000000")
        r.addLayout(field(_T("SWO, бод"), self.swo_baud))
        self.swo_ports = LineEdit()
        self.swo_ports.setText("0")
        self.swo_ports.setToolTip(_T("Стимул-порти для показу, через кому (0 — printf)"))
        self.swo_ports.setFixedWidth(90)
        r.addLayout(field(_T("ITM-порти"), self.swo_ports))
        self.swo_btn = PrimaryPushButton(FIF.PLAY, _T("Старт"))
        self.swo_btn.clicked.connect(self.toggle_swo)
        r.addLayout(field(" ", self.swo_btn))
        r.addStretch(1)
        lay.addLayout(r)
        r = QHBoxLayout()
        self.swo_cpu = LineEdit()
        self.swo_cpu.setText("72000000")
        self.swo_cpu.setFixedWidth(120)
        r.addLayout(field(_T("Частота ядра, Гц"), self.swo_cpu))
        b = PushButton(FIF.COPY, _T("Команда OpenOCD для SWO"))
        b.clicked.connect(lambda: copy_text(itm.openocd_swo_command(parse_int(self.swo_cpu.text(), 72_000_000),
                                                                    parse_int(self.swo_baud.text(), 2_000_000))))
        r.addLayout(field(" ", b))
        self.swo_stats = set_secondary(CaptionLabel(""))
        r.addLayout(field(" ", self.swo_stats), 1)
        lay.addLayout(r)
        self.swo_out = QPlainTextEdit()
        self.swo_out.setReadOnly(True)
        self.swo_out.setFont(mono_font(10))
        self.swo_out.setMaximumBlockCount(20000)
        self.swo_out.setPlaceholderText(_T("Вивід SWO/ITM з'явиться тут після «Старт»."))
        lay.addWidget(self.swo_out, 1)
        hint = CaptionLabel(_T("У прошивці: ITM_SendChar() (CMSIS) або _write() → ITM. Без OpenOCD можна під'єднати пін SWO "
                      "(PB3 на STM32F1/F4) до RX будь-якого USB-UART, що тягне 2 Мбод, і обрати «USB-UART»."))
        hint.setWordWrap(True)
        set_secondary(hint)
        lay.addWidget(hint)
        self.swo_thread = None
        self._swo_src_changed()
        return w

    def _swo_src_changed(self, *_):
        tcp = self.swo_src.currentData() == "tcp"
        self.swo_host.setEnabled(tcp)
        self.swo_port.setEnabled(not tcp)

    def toggle_swo(self):
        if self.swo_thread:
            self.swo_thread.stop()
            self.swo_thread = None
            self.swo_btn.setText(_T("Старт"))
            self.swo_btn.setIcon(FIF.PLAY)
            return
        ports = {int(x) for x in self.swo_ports.text().replace(" ", "").split(",") if x.isdigit()} or {0}
        if self.swo_src.currentData() == "tcp":
            host, _, port = self.swo_host.text().partition(":")
            src = ("tcp", host or "127.0.0.1", int(port or 3344))
        else:
            src = ("uart", self.swo_port.currentData(), parse_int(self.swo_baud.text(), 2_000_000))
        self.swo_thread = SwoReader(src, ports)
        self.swo_thread.text.connect(self._swo_text)
        self.swo_thread.failed.connect(lambda e: (self.swo_out.appendPlainText(f"✖ {e}"), self.toggle_swo()))
        self.swo_thread.start()
        self.swo_btn.setText(_T("Стоп"))
        self.swo_btn.setIcon(FIF.CLOSE)

    def _swo_text(self, text, stats):
        cur = self.swo_out.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.insertText(text)
        self.swo_out.setTextCursor(cur)
        self.swo_out.ensureCursorVisible()
        self.swo_stats.setText("  ".join(f"{k}: {v}" for k, v in stats.items() if v))

    def shutdown(self):
        if self.swo_thread:
            self.swo_thread.stop()
        self.w.shutdown()


class SwoReader(QThread):
    text = pyqtSignal(str, dict)
    failed = pyqtSignal(str)

    def __init__(self, src, ports):
        super().__init__()
        self.src, self.ports = src, ports
        self._stop = False

    def stop(self):
        self._stop = True
        self.wait(2000)

    def run(self):
        dec = itm.ItmDecoder()
        try:
            if self.src[0] == "tcp":
                s = socket.create_connection(self.src[1:], timeout=3)
                s.settimeout(0.2)
                read = lambda: s.recv(4096)          # noqa: E731
                close = s.close
            else:
                import serial
                s = serial.Serial(self.src[1], self.src[2], timeout=0.2)
                read = lambda: s.read(4096)          # noqa: E731
                close = s.close
        except Exception as e:
            self.failed.emit(_TF('Не вдалося відкрити джерело SWO: {0}', e))
            return
        try:
            while not self._stop:
                try:
                    data = read()
                except socket.timeout:
                    continue
                if data == b"" and self.src[0] == "tcp":
                    self.failed.emit(_T("OpenOCD закрив з'єднання SWO"))
                    return
                if not data:
                    continue
                out = "".join(p.decode("latin-1") for port, p in dec.feed(data) if port in self.ports)
                if out:
                    self.text.emit(out, dict(dec.stats))
        finally:
            close()
