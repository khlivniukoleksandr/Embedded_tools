"""Вкладки «Betaflight / INAV», «ELRS / CRSF», «DroneCAN»."""
from core.i18n import _T, _TF
import collections
import os
import time

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout,
                             QHBoxLayout, QHeaderView, QFrame, QLabel, QMenu, QMessageBox, QProgressBar, QScrollArea, QSlider, QSpinBox, QSplitter,
                             QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import CaptionLabel, ComboBox, LineEdit, PrimaryPushButton, PushButton, TransparentPushButton
from qfluentwidgets import FluentIcon as FIF
from core.ui import Card, Chip, LogView, kind_color, mono_font, set_secondary

from core.app_settings import settings
from .widgets import Gauge, SeriesPlot


def _need(page, proto, text):
    if page.proto != proto or not page.link.is_open():
        page.notify.emit(_T("Дрони"), text, "warn")
        return False
    return True


# =============================================== Betaflight / INAV ===============================================
class BetaflightTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.ses = page.msp
        self.last_diff = ""
        self._pending_backup = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        sp = QSplitter()
        # ---------- ліва колонка: стан і мотори ----------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 6, 0)
        st = Card(_T("Польотник"))
        self.info = QLabel(_T("Підключіться до польотника Betaflight / INAV по USB (протокол MSP)"))
        self.info.setWordWrap(True)
        st.body.addWidget(self.info)
        grid = QGridLayout()
        self.g = {}
        for i, (k, t, u) in enumerate((("armed", _T("Стан"), ""), ("mode", _T("Режими"), ""), ("bat", _T("Батарея"), "V"),
                                       ("cycle", _T("Цикл"), "µs"), ("att", _T("Положення"), ""), ("rssi", "RSSI", "%"))):
            w = Gauge(t, u)
            self.g[k] = w
            grid.addWidget(w, i // 3, i % 3)
        st.body.addLayout(grid)
        r = QHBoxLayout()
        # перезавантаження — окрема кнопка, калібрування — у меню: колонка вужча, вкладка вміщається в 1366 px
        def ask(title, fn):
            return lambda _=False: self._confirm(_TF("{0}? Польотник має лежати рівно й нерухомо.", title), fn)

        reboot = _T("↻ Перезавантажити")
        b = PushButton(FIF.SYNC, reboot.replace("↻ ", ""))
        b.clicked.connect(ask(reboot, self.ses.reboot))
        r.addWidget(b)
        cal_menu = QMenu(self)
        for t, fn in ((_T("Калібрувати акселерометр"), self.ses.calibrate_acc),
                      (_T("Калібрувати компас"), self.ses.calibrate_mag)):
            cal_menu.addAction(t, ask(t, fn))
        b = PushButton(FIF.SEND, _T("Калібрування"))
        b.setMenu(cal_menu)
        r.addWidget(b)
        r.addStretch(1)
        st.body.addLayout(r)
        ll.addWidget(st)
        mc = Card(_T("Мотори"), _T("Тест моторів — ЛИШЕ БЕЗ ПРОПЕЛЕРІВ. Після зняття галочки мотори зупиняються."))
        self.bars = []
        bl = QGridLayout()
        for i in range(8):
            lbl = QLabel(f"M{i + 1}")
            bar = QProgressBar()
            bar.setRange(1000, 2000)
            bar.setFormat("%v")
            bar.setTextVisible(True)
            bl.addWidget(lbl, i // 2, (i % 2) * 2)
            bl.addWidget(bar, i // 2, (i % 2) * 2 + 1)
            self.bars.append((lbl, bar))
        mc.body.addLayout(bl)
        r = QHBoxLayout()
        self.props_off = QCheckBox(_T("Пропелери зняті, я розумію ризик"))
        self.props_off.toggled.connect(self._safety)
        r.addWidget(self.props_off)
        self.motor_sel = ComboBox()
        self.motor_sel.addItem(_T("усі мотори"), userData=-1)
        for i in range(8):
            self.motor_sel.addItem(f"M{i + 1}", userData=i)
        r.addWidget(self.motor_sel)
        mc.body.addLayout(r)
        r = QHBoxLayout()
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(1000, 1400)
        self.slider.setValue(1000)
        self.slider.setEnabled(False)
        self.slider.valueChanged.connect(self._motor)
        r.addWidget(self.slider, 1)
        self.slider_lbl = QLabel("1000")
        r.addWidget(self.slider_lbl)
        b = PushButton(FIF.CLOSE, _T("Стоп"))
        b.clicked.connect(lambda: self.props_off.setChecked(False))
        r.addWidget(b)
        mc.body.addLayout(r)
        ll.addWidget(mc)
        ll.addStretch(1)
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setWidget(left)
        left_scroll.setMinimumWidth(left.minimumSizeHint().width() + 12)
        sp.addWidget(left_scroll)
        # ---------- права колонка: CLI ----------
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        r = QHBoxLayout()
        self.cli_chip = Chip(_T("CLI вимкнено"), "dim")
        r.addWidget(self.cli_chip)
        for t, cmd in (("diff all", "diff all"), ("dump", "dump"), ("status", "status"), ("version", "version"),
                       ("get", "get "), ("tasks", "tasks")):
            b = TransparentPushButton(t)
            b.setToolTip(_TF("Надіслати в CLI: {0}", cmd.strip()))
            b.clicked.connect(lambda _=False, c=cmd: self._quick(c))
            r.addWidget(b)
        r.addStretch(1)
        rl.addLayout(r)
        r = QHBoxLayout()
        b = PrimaryPushButton(FIF.SAVE, _T("Резервна копія"))
        b.setToolTip(_T("Зберегти diff all у файл"))
        b.clicked.connect(self._backup)
        r.addWidget(b)
        b = PushButton(FIF.SCROLL, _T("Порівняти…"))
        b.setToolTip(_T("Порівняти поточний diff all з файлом або два файли між собою"))
        b.clicked.connect(self._compare)
        r.addWidget(b)
        b = PushButton(FIF.FOLDER, _T("Відновити…"))
        b.setToolTip(_T("Надіслати команди з файлу diff/dump у CLI (потім — save)"))
        b.clicked.connect(self._restore)
        r.addWidget(b)
        r.addStretch(1)
        exit_menu = QMenu(self)
        exit_menu.addAction(_T("save + перезапуск"),
                            lambda: self._confirm(_T("Зберегти зміни (save) і перезавантажити польотник?"),
                                                  lambda: self.ses.exit_cli(save=True)))
        exit_menu.addAction(_T("exit без збереження"),
                            lambda: self._confirm(_T("Вийти з CLI без збереження? Незбережені зміни буде втрачено."),
                                                  lambda: self.ses.exit_cli(save=False)))
        b = PushButton(FIF.RETURN, _T("Вийти з CLI"))
        b.setMenu(exit_menu)
        r.addWidget(b)
        rl.addLayout(r)
        self.cli_out = LogView(20000)
        self.cli_out.setFont(mono_font())
        rl.addWidget(self.cli_out, 1)
        r = QHBoxLayout()
        self.cli_in = LineEdit()
        self.cli_in.setPlaceholderText(_T("команда CLI (Enter): set p_roll = 50, get rate, resource, serial…"))
        self.cli_in.returnPressed.connect(self._send)
        r.addWidget(self.cli_in, 1)
        b = PushButton(_T("Надіслати"))
        b.clicked.connect(self._send)
        r.addWidget(b)
        rl.addLayout(r)
        sp.addWidget(right)
        sp.setSizes([460, 700])
        lay.addWidget(sp)
        self.ses.cli_done.connect(self._cli_done)
        self.ses.cli_mode.connect(self._cli_mode)
        self.ses.cli_text.connect(lambda t: None)

    def _confirm(self, text, fn):
        if not _need(self.page, "msp", _T("Підключіться до польотника Betaflight / INAV (MSP)")):
            return
        if QMessageBox.question(self, _T("Підтвердження"), text) == QMessageBox.StandardButton.Yes:
            fn()

    def _safety(self, on):
        if on and not _need(self.page, "msp", _T("Підключіться до польотника Betaflight / INAV (MSP)")):
            self.props_off.setChecked(False)
            return
        if on and self.page.msp.summary().get("armed"):
            QMessageBox.warning(self, _T("Тест моторів"), _T("Польотник озброєний — тест моторів заборонено"))
            self.props_off.setChecked(False)
            return
        self.slider.setEnabled(on)
        if not on:
            self.slider.setValue(1000)
            self.ses.set_motors(None)

    def _motor(self, v):
        self.slider_lbl.setText(str(v))
        if not self.props_off.isChecked():
            return
        sel = self.motor_sel.currentData()
        vals = [v if sel in (-1, i) else 1000 for i in range(8)]
        self.ses.set_motors(vals)

    def _cli_mode(self, on):
        self.cli_chip.set(_T("CLI активний — MSP призупинено") if on else _T("CLI вимкнено"), "warn" if on else "dim")
        if not on:
            self.cli_out.log(_T("— вихід з CLI (польотник перезавантажується) —"), "dim")

    def _quick(self, cmd):
        if cmd.endswith(" "):
            self.cli_in.setText(cmd)
            self.cli_in.setFocus()
            return
        self._run(cmd)

    def _send(self):
        cmd = self.cli_in.text().strip()
        if not cmd:
            return
        low = cmd.lower()
        if low in ("save", "exit", "defaults", "bl", "dfu", "msc") or low.startswith(("defaults", "bl ", "flash_erase")):
            if QMessageBox.question(self, _T("CLI"), _TF("«{0}» перезавантажить або змінить польотник. Продовжити?", cmd)) \
                    != QMessageBox.StandardButton.Yes:
                return
        self.cli_in.clear()
        self._run(cmd)

    def _run(self, cmd):
        if not _need(self.page, "msp", _T("Підключіться до польотника Betaflight / INAV (MSP)")):
            return
        self.cli_out.log("# " + cmd, "tx", stamp=False)
        if cmd.lower() in ("save", "exit"):
            self.ses.exit_cli(save=cmd.lower() == "save")
            return
        self.ses.cli(cmd)

    def _cli_done(self, cmd, text):
        for ln in text.splitlines():
            self.cli_out.log(ln, "err" if ln.startswith(("###ERROR", "Invalid", "ERROR")) else "rx", stamp=False)
        if cmd.lower().startswith(("diff", "dump")):
            self.last_diff = text
            if self._pending_backup:
                path = self._pending_backup
                self._pending_backup = None
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text.replace("\r", "") + "\n")
                self.page.notify.emit(_T("Дрони"), _TF("Резервну копію збережено: {0}", path), "ok")
            elif getattr(self, "_compare_with", None):
                other, label = self._compare_with
                self._compare_with = None
                show_cfg_diff(self, other, text, (label, _T("польотник")))

    def _backup(self):
        if not _need(self.page, "msp", _T("Підключіться до польотника Betaflight / INAV (MSP)")):
            return
        s = self.page.msp.summary()
        name = f"BTFL_{s.get('name') or s.get('board') or 'fc'}_{time.strftime('%Y%m%d_%H%M')}.txt".replace(" ", "_")
        path, _ = QFileDialog.getSaveFileName(self, _T("Резервна копія налаштувань"),
                                              os.path.join(settings.get("drone_bf_dir") or "", name), "Text (*.txt)")
        if not path:
            return
        settings.put(drone_bf_dir=os.path.dirname(path))
        self._pending_backup = path
        self._run("diff all")

    def _compare(self):
        a, _ = QFileDialog.getOpenFileName(self, _T("Файл diff / dump"), settings.get("drone_bf_dir") or "", "Text (*.txt);;*")
        if not a:
            return
        with open(a, encoding="utf-8", errors="replace") as f:
            ta = f.read()
        if self.page.proto == "msp" and self.page.link.is_open():
            self._compare_with = (ta, os.path.basename(a))
            self._run("diff all")
            return
        b, _ = QFileDialog.getOpenFileName(self, _T("Другий файл"), os.path.dirname(a), "Text (*.txt);;*")
        if b:
            with open(b, encoding="utf-8", errors="replace") as f:
                show_cfg_diff(self, ta, f.read(), (os.path.basename(a), os.path.basename(b)))

    def _restore(self):
        if not _need(self.page, "msp", _T("Підключіться до польотника Betaflight / INAV (MSP)")):
            return
        path, _ = QFileDialog.getOpenFileName(self, _T("Відновити з файлу"), settings.get("drone_bf_dir") or "", "Text (*.txt);;*")
        if not path:
            return
        with open(path, encoding="utf-8", errors="replace") as f:
            cmds = [ln.strip() for ln in f.read().splitlines()
                    if ln.strip() and not ln.strip().startswith("#") and ln.strip().lower() not in ("save", "exit")]
        if QMessageBox.question(self, _T("Відновлення"), _TF("Надіслати {0} команд у CLI? Після перевірки натисніть "
                                                             "«save + перезапуск».", len(cmds))) != QMessageBox.StandardButton.Yes:
            return
        for c in cmds:
            self._run(c)

    def refresh(self):
        s = self.page.msp.summary()
        if self.page.proto != "msp" or not s.get("connected"):
            return
        self.info.setText(" · ".join(str(x) for x in (s.get("variant"), s.get("version"), s.get("board"), s.get("name"),
                                                     _TF("MSP API {0}", s["api"]) if s.get("api") else None) if x))
        self.g["armed"].set(_T("ARMED") if s.get("armed") else _T("disarmed"), "", None, "err" if s.get("armed") else "ok")
        self.g["mode"].set(str(s.get("mode") or "—")[:24], "", None, "info")
        v = s.get("vbat")
        per = v / s["cells"] if v and s.get("cells") else None
        self.g["bat"].set(f"{v:.2f}" if v else "—", (_TF("{0}S · {1:.2f} В/банку", s["cells"], per) if per else "") +
                          (_TF(" · {0:.1f} А", s["ibat"]) if s.get("ibat") is not None else ""), None,
                          "ok" if not per or per > 3.6 else "warn" if per > 3.45 else "err")
        self.g["cycle"].set(str(s.get("cycle") or "—"), _TF("{0:.1f} кГц", 1000 / s["cycle"]) if s.get("cycle") else "", None, "ok")
        if s.get("roll") is not None:
            self.g["att"].set(f"{s['roll']:+.0f}° {s['pitch']:+.0f}°", _TF("курс {0:.0f}°", s.get("yaw") or 0), None, "ok")
        self.g["rssi"].set(str(s.get("rssi") if s.get("rssi") is not None else "—"), "", (s.get("rssi") or 0) / 100, "ok")
        motors = s.get("motors") or []
        for i, (lbl, bar) in enumerate(self.bars):
            vis = i < max(4, len([m for m in motors if m]))
            lbl.setVisible(vis)
            bar.setVisible(vis)
            if i < len(motors):
                bar.setValue(int(max(1000, min(2000, motors[i] or 1000))))


def show_cfg_diff(parent, a, b, labels):
    from .msp import diff_configs
    rows = diff_configs(a, b)
    d = QDialog(parent)
    d.setWindowTitle(_T("Порівняння налаштувань"))
    d.resize(900, 560)
    lay = QVBoxLayout(d)
    lay.addWidget(QLabel(_TF("Відмінностей: {0}", len(rows)) if rows else _T("Налаштування однакові ✓")))
    t = QTableWidget(len(rows), 3)
    t.setHorizontalHeaderLabels([_T("Розділ"), labels[0], labels[1]])
    t.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    t.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
    t.verticalHeader().setVisible(False)
    t.setFont(mono_font())
    for i, (k, va, vb) in enumerate(rows):
        t.setItem(i, 0, QTableWidgetItem(k.split("|")[0] or "master"))
        for c, v in ((1, va), (2, vb)):
            it = QTableWidgetItem(v if v is not None else "—")
            if v is None:
                it.setForeground(QColor(kind_color("dim")))
            t.setItem(i, c, it)
    lay.addWidget(t, 1)
    d.exec()


# =============================================== ELRS / CRSF ===============================================
class ElrsTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.cf = page.crsf
        self.addr = None
        self._editing = False
        self.hist = collections.deque(maxlen=1200)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        b = PrimaryPushButton(FIF.WIFI, _T("Знайти пристрої (ping)"))
        b.clicked.connect(self._ping)
        r.addWidget(b)
        r.addWidget(QLabel(_T("Синхробайт")))
        self.sync = ComboBox()
        for k, t in ((0xC8, _T("0xC8 — польотник / приймач")), (0xEE, _T("0xEE — TX-модуль"))):
            self.sync.addItem(t, userData=k)
        self.sync.setToolTip(_T("Як адресувати кадри: через UART польотника/приймача — 0xC8; напряму в TX-модуль — 0xEE"))
        self.sync.currentIndexChanged.connect(lambda: setattr(self.cf, "sync", self.sync.currentData()))
        r.addWidget(self.sync)
        self.dev = ComboBox()
        self.dev.setMinimumWidth(260)
        self.dev.currentIndexChanged.connect(self._dev_changed)
        r.addWidget(self.dev)
        self.b_load = PushButton(FIF.DOWNLOAD, _T("Прочитати параметри"))
        self.b_load.clicked.connect(self._load)
        r.addWidget(self.b_load)
        r.addStretch(1)
        lay.addLayout(r)
        sp = QSplitter()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([_T("Параметр"), _T("Значення"), ""])
        self.tree.setColumnWidth(0, 260)
        self.tree.setColumnWidth(1, 260)
        sp.addWidget(self.tree)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        grid = QGridLayout()
        self.g = {}
        for i, (k, t, u) in enumerate((("rssi", "RSSI", "dBm"), ("lq", "LQ", "%"), ("snr", "SNR", "dB"),
                                       ("pwr", _T("Потужність"), "mW"), ("down", _T("Телеметрія ↓"), ""),
                                       ("mode", _T("Режим RF"), ""))):
            w = Gauge(t, u)
            self.g[k] = w
            grid.addWidget(w, i // 3, i % 3)
        rl.addLayout(grid)
        self.plot = SeriesPlot()
        rl.addWidget(self.plot, 1)
        self.dev_info = CaptionLabel("")
        self.dev_info.setWordWrap(True)
        set_secondary(self.dev_info)
        rl.addWidget(self.dev_info)
        sp.addWidget(right)
        sp.setSizes([560, 520])
        lay.addWidget(sp, 1)
        self.cf.devices_changed.connect(self._devices)
        self.cf.field_loaded.connect(self._field)
        self.cf.load_done.connect(lambda a: self.page.log_note(_TF("ELRS: параметри {0} прочитано", hex(a)), "ok"))
        self.cf.command_state.connect(self._cmd_state)
        self.cf.note.connect(lambda t: self.page.log_note(t, "warn"))

    def _ping(self):
        if _need(self.page, "crsf", _T("Підключіться до лінії CRSF (протокол CRSF / ELRS)")):
            self.cf.ping()

    def _devices(self):
        cur = self.dev.currentData()
        self.dev.blockSignals(True)
        self.dev.clear()
        for a, d in sorted(self.cf.devices.items()):
            self.dev.addItem(f"{hex(a)} · {d.get('name', '?')}" + (f" · v{d['sw']}" if d.get("sw") else ""), userData=a)
        i = self.dev.findData(cur) if cur is not None else 0
        self.dev.setCurrentIndex(max(0, i))
        self.dev.blockSignals(False)
        self._dev_changed()

    def _dev_changed(self, *_):
        a = self.dev.currentData()
        if a is None or a == self.addr:
            return
        self.addr = a
        d = self.cf.devices.get(a, {})
        self.dev_info.setText(_TF("Пристрій {0}: «{1}», ПЗ {2}, серійний {3}, параметрів {4}", hex(a), d.get("name"),
                                  d.get("sw", "?"), d.get("serial", "?"), d.get("param_count", "?")))
        self._rebuild()

    def _load(self):
        if self.addr is None:
            self._ping()
            return
        self.tree.clear()
        self.cf.load_fields(self.addr)

    def _field(self, addr, _idx, _f):
        if addr == self.addr:
            self._rebuild()

    def _rebuild(self):
        from .crsf import T_COMMAND, T_FLOAT, T_FOLDER, T_INFO, T_SELECT, T_STRING, INT_SIZE, display_value
        if self._editing:
            return
        self.tree.clear()
        parents = {0: None}
        for depth, f in self.cf.tree(self.addr):
            par = parents.get(f["parent"])
            it = QTreeWidgetItem(par if par is not None else self.tree, [f["name"], display_value(f), ""])
            if par is None:
                self.tree.addTopLevelItem(it)
            parents[f["index"]] = it
            t = f["type"]
            if t == T_FOLDER:
                f0 = it.font(0)
                f0.setBold(True)
                it.setFont(0, f0)
                it.setExpanded(True)
            elif t == T_SELECT:
                cb = QComboBox()
                cb.addItems(f.get("options") or [])
                cb.setCurrentIndex(f.get("value", 0))
                cb.activated.connect(lambda i, ff=f: self.cf.write(self.addr, ff, i))
                self.tree.setItemWidget(it, 1, cb)
            elif t in INT_SIZE or t == T_FLOAT:
                sb = QDoubleSpinBox() if t == T_FLOAT else QSpinBox()
                if t == T_FLOAT:
                    sb.setDecimals(f.get("prec", 0))
                    sb.setSingleStep(f.get("step") or 1)
                sb.setRange(f.get("min") or 0, f.get("max") or 0)
                sb.setValue(f.get("value") or 0)
                if f.get("unit"):
                    sb.setSuffix(" " + f["unit"])
                sb.editingFinished.connect(lambda s=sb, ff=f: self.cf.write(self.addr, ff, s.value()))
                self.tree.setItemWidget(it, 1, sb)
            elif t == T_COMMAND:
                b = PushButton(FIF.PLAY, _T("Виконати"))
                b.clicked.connect(lambda _=False, ff=f: self._command(ff))
                self.tree.setItemWidget(it, 2, b)
            elif t in (T_INFO, T_STRING):
                it.setForeground(1, QColor(kind_color("dim")))

    def _command(self, f):
        if QMessageBox.question(self, "ELRS", _TF("Виконати «{0}»?", f["name"])) == QMessageBox.StandardButton.Yes:
            self.cf.command(self.addr, f)

    def _cmd_state(self, addr, f):
        from .crsf import CMD_CONFIRM, CMD_CONFIRM_NEEDED, CMD_CANCEL
        if f.get("status") == CMD_CONFIRM_NEEDED:
            r = QMessageBox.question(self, "ELRS", f.get("info") or _T("Підтвердити?"))
            self.cf.command(addr, f, CMD_CONFIRM if r == QMessageBox.StandardButton.Yes else CMD_CANCEL)
        elif f.get("info"):
            self.page.log_note(f"ELRS · {f['name']}: {f['info']}", "info")

    def refresh(self):
        ln = self.cf.link()
        if not ln or self.page.proto != "crsf":
            return
        self.g["rssi"].set(str(ln["rssi1"]), _TF("ант. 2: {0} · активна {1}", ln["rssi2"], ln["antenna"]),
                           max(0, min(1, (ln["rssi1"] + 120) / 70)), "ok" if ln["rssi1"] > -95 else "warn")
        self.g["lq"].set(str(ln["lq"]), "", ln["lq"] / 100, "ok" if ln["lq"] > 70 else "warn" if ln["lq"] > 40 else "err")
        self.g["snr"].set(str(ln["snr"]), "", None, "ok" if ln["snr"] > 0 else "warn")
        self.g["pwr"].set(str(ln["tx_power"]), "", None, "ok")
        self.g["down"].set(f"{ln['d_lq']}%", f"RSSI {ln['d_rssi']} · SNR {ln['d_snr']}", ln["d_lq"] / 100, "ok")
        self.g["mode"].set(str(ln["rf_mode"]), "", None, "info")
        ts = ln.get("ts") or time.time()
        if not self.hist or self.hist[-1][0] != ts:
            self.hist.append((ts, ln["rssi1"], ln["lq"]))
        now = time.time()
        h = [x for x in self.hist if now - x[0] < 120]
        self.plot.set_series([("RSSI, dBm", [x[0] - now for x in h], [x[1] for x in h]),
                              ("LQ, %", [x[0] - now for x in h], [x[2] for x in h])])


# =============================================== DroneCAN ===============================================
class DroneCanTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.bus = page.can
        self.params = {}            # (вузол) → {index: dict}
        self._n_rows = -1
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        c = Card(_T("Адаптер SLCAN"), _T("CANable / USBtin / Lawicel або польотник із SLCAN (ArduPilot: CAN_SLCAN_CPORT). "
                                         "Стандартна швидкість DroneCAN — 1 Мбіт/с."))
        r = QHBoxLayout()
        r.addWidget(QLabel(_T("Швидкість шини")))
        self.bitrate = ComboBox()
        for code, t in (("S8", "1 Mbit/s"), ("S6", "500 kbit/s"), ("S5", "250 kbit/s"), ("S4", "125 kbit/s")):
            self.bitrate.addItem(t, userData=code)
        r.addWidget(self.bitrate)
        self.listen = QCheckBox(_T("лише слухати (безпечно)"))
        self.listen.setChecked(True)
        self.listen.setToolTip(_T("Адаптер не передає й не підтверджує кадри. Зніміть, щоб надсилати запити вузлам "
                                  "(GetNodeInfo, параметри, перезапуск)."))
        self.listen.toggled.connect(self._mode)
        r.addWidget(self.listen)
        self.alloc = QCheckBox(_T("сервер динамічних адрес"))
        self.alloc.setToolTip(_T("Видавати Node ID вузлам без адреси (зазвичай це робить польотник; вмикайте, якщо на шині "
                                 "лише адаптер і периферія)"))
        self.alloc.toggled.connect(lambda on: setattr(self.bus, "allocator", on))
        r.addWidget(self.alloc)
        r.addWidget(QLabel(_T("Наш Node ID")))
        self.local_id = QSpinBox()
        self.local_id.setRange(1, 127)
        self.local_id.setValue(125)
        self.local_id.valueChanged.connect(lambda v: setattr(self.bus, "local_id", v))
        r.addWidget(self.local_id)
        r.addStretch(1)
        c.body.addLayout(r)
        lay.addWidget(c)
        sp = QSplitter(Qt.Orientation.Vertical)
        top = QSplitter()
        self.nodes = QTableWidget(0, 7)
        self.nodes.setHorizontalHeaderLabels(["ID", _T("Назва"), _T("Здоров'я"), _T("Режим"), _T("Аптайм"), _T("ПЗ / залізо"),
                                              _T("Повідомлення")])
        self.nodes.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.nodes.verticalHeader().setVisible(False)
        self.nodes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.nodes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.nodes.itemSelectionChanged.connect(self._node_sel)
        top.addWidget(self.nodes)
        det = QWidget()
        dl = QVBoxLayout(det)
        dl.setContentsMargins(6, 0, 0, 0)
        r = QHBoxLayout()
        for icon, t, fn in ((FIF.INFO, _T("Інфо"), lambda n: self.bus.get_node_info(n)),
                            (FIF.SETTING, _T("Параметри"), self._read_params),
                            (FIF.SAVE, _T("Зберегти у вузлі"), lambda n: self.bus.param_save(n)),
                            (FIF.SYNC, _T("Перезапуск"), self._restart)):
            b = PushButton(icon, t)
            b.clicked.connect(lambda _=False, f=fn: self._act(f))
            r.addWidget(b)
        dl.addLayout(r)
        self.data = QTreeWidget()
        self.data.setHeaderLabels([_T("Дані вузла"), _T("Значення")])
        self.data.setFont(mono_font())
        dl.addWidget(self.data, 1)
        top.addWidget(det)
        top.setSizes([620, 460])
        sp.addWidget(top)
        bot = QSplitter()
        self.ptable = QTableWidget(0, 5)
        self.ptable.setHorizontalHeaderLabels([_T("Параметр вузла"), _T("Значення"), _T("За замовч."), "min", "max"])
        self.ptable.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.ptable.verticalHeader().setVisible(False)
        self.ptable.itemChanged.connect(self._param_edit)
        bot.addWidget(self.ptable)
        self.log = LogView(2000)
        self.log.setPlaceholderText(_T("debug.LogMessage від вузлів, події шини"))
        bot.addWidget(self.log)
        sp.addWidget(bot)
        sp.setSizes([380, 240])
        lay.addWidget(sp, 1)
        self.bus.param_received.connect(self._param)
        self.bus.note.connect(lambda t: self.log.log(t, "info"))
        self.bus.nodes_changed.connect(lambda: setattr(self, "_n_rows", -1))
        self._log_n = 0

    def _mode(self, listen):
        self.bus.listen_only = listen
        if self.page.proto == "dronecan" and self.page.link.is_open():
            self.bus.start(self.bitrate.currentData())

    def _sel_node(self):
        r = self.nodes.currentRow()
        it = self.nodes.item(r, 0) if r >= 0 else None
        return int(it.text()) if it else None

    def _act(self, fn):
        n = self._sel_node()
        if n is None:
            self.page.notify.emit(_T("Дрони"), _T("Оберіть вузол у таблиці"), "warn")
            return
        if self.listen.isChecked():
            self.page.notify.emit(_T("Дрони"), _T("Зніміть «лише слухати», щоб надсилати запити"), "warn")
            return
        fn(n)

    def _restart(self, n):
        if QMessageBox.question(self, "DroneCAN", _TF("Перезапустити вузол {0}?", n)) == QMessageBox.StandardButton.Yes:
            self.bus.restart_node(n)

    def _read_params(self, n):
        self.params[n] = {}
        self.ptable.setRowCount(0)
        self._pnode = n
        self.bus.param_get(n, 0)

    def _param(self, node, idx, f):
        if not f.get("name"):
            self.log.log(_TF("Вузол {0}: параметрів {1}", node, len(self.params.get(node, {}))), "ok")
            return
        p = self.params.setdefault(node, {})
        if idx >= 0:
            p[idx] = f
            self.bus.param_get(node, idx + 1)
        else:                                   # відповідь на запис
            for k, v in p.items():
                if v["name"] == f["name"]:
                    p[k] = f
        if node == getattr(self, "_pnode", None):
            self._fill_params(node)

    def _fill_params(self, node):
        p = self.params.get(node, {})
        self.ptable.blockSignals(True)
        self.ptable.setRowCount(len(p))
        for row, (idx, f) in enumerate(sorted(p.items())):
            for c, v in enumerate((f["name"], f["value"], f.get("default"), f.get("min"), f.get("max"))):
                it = QTableWidgetItem("" if v is None else (f"{v:.6g}" if isinstance(v, float) else str(v)))
                if c != 1:
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                it.setData(Qt.ItemDataRole.UserRole, idx)
                self.ptable.setItem(row, c, it)
        self.ptable.blockSignals(False)

    def _param_edit(self, it):
        node = getattr(self, "_pnode", None)
        if it.column() != 1 or node is None:
            return
        f = self.params.get(node, {}).get(it.data(Qt.ItemDataRole.UserRole))
        if not f:
            return
        old = f["value"]
        txt = it.text().strip()
        try:
            v = (txt.lower() in ("1", "true", "yes", "on")) if isinstance(old, bool) else int(txt) if isinstance(old, int) \
                else float(txt.replace(",", ".")) if isinstance(old, float) else txt
        except ValueError:
            self._fill_params(node)
            return
        self.bus.param_set(node, f["name"], v)

    def _node_sel(self):
        n = self._sel_node()
        if n is None:
            return
        self._pnode = n
        self._fill_params(n)
        self._details()

    def _details(self):
        n = self._sel_node()
        node = self.bus.nodes.get(n)
        if not node:
            return
        self.data.clear()
        for title, d in [(_T("Інформація"), node.get("info") or {}), (_T("Стан"), node.get("status") or {})] + \
                sorted((node.get("data") or {}).items()):
            top = QTreeWidgetItem(self.data, [title, ""])
            for k, v in d.items():
                QTreeWidgetItem(top, [k, f"{v:.5g}" if isinstance(v, float) else
                                     ", ".join(f"{x:.4g}" for x in v) if isinstance(v, list) and v and isinstance(v[0], float)
                                     else str(v)])
            top.setExpanded(True)
        self.data.resizeColumnToContents(0)

    def refresh(self):
        rows = self.bus.node_rows()
        sel = self._sel_node()
        if len(rows) != self._n_rows:
            self._n_rows = len(rows)
            self.nodes.setRowCount(len(rows))
        for i, r in enumerate(rows):
            up = r["uptime"]
            vals = (str(r["id"]), r["name"], r["health"], r["mode"],
                    "" if up is None else f"{up // 3600}:{up // 60 % 60:02d}:{up % 60:02d}",
                    " / ".join(x for x in (r["sw"], r["hw"]) if x),
                    ", ".join(f"{k} ×{v}" for k, v in sorted(r["msgs"].items())))
            for c, v in enumerate(vals):
                it = self.nodes.item(i, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.nodes.setItem(i, c, it)
                if it.text() != v:
                    it.setText(v)
            col = kind_color({"OK": "ok", "WARNING": "warn", "ERROR": "err", "CRITICAL": "err"}.get(r["health"], ""))
            if col:
                self.nodes.item(i, 2).setForeground(QColor(col))
            if r["age"] > 3:
                for c in range(7):
                    self.nodes.item(i, c).setForeground(QColor(kind_color("dim")))
        if sel is not None:
            for i, r in enumerate(rows):
                if r["id"] == sel and self.nodes.currentRow() != i:
                    self.nodes.selectRow(i)
            self._details()
        new = min(len(self.bus.log), self.bus.log_seq - self._log_n)
        for ts, src, lvl, source, text in (self.bus.log[-new:] if new > 0 else []):
            self.log.log(f"[{src}] {lvl} {source}: {text}", "err" if lvl == "ERROR" else "warn" if lvl == "WARNING" else "rx")
        self._log_n = self.bus.log_seq
