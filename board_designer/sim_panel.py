"""Вкладка «▶ Симуляція» конструктора: запуск прошивки обраної плати в емуляторі, термінал UART,
стан GPIO на схемі (світлодіоди, реле), керування входами (кнопки) для STM32/Renode."""
from core.i18n import _T, _TF
import os
import re

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QTextCursor
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
                             QProgressBar, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import ComboBox, LineEdit, PrimaryPushButton, PushButton

from core.app_settings import settings
from core.ui import Chip, LogView, kind_color, mono_font
from . import emulator, export, library, model

LED_COLORS = {"red": "#ef4444", "yellow": "#facc15", "green": "#22c55e", "green_hb": "#22c55e", "blue": "#3b82f6",
              "white": "#f8fafc", "ir": "#a855f7"}
ACTUATORS = {"relay1": ("#f59e0b", _T("РЕЛЕ ON"), 0), "relay4": ("#f59e0b", _T("РЕЛЕ ON"), 0), "buzzer": ("#f472b6", "🔊", 1),
             "vibro": ("#f472b6", "〰 ON", 1), "mosfet": ("#f59e0b", "ON", 1), "uln2003": ("#f59e0b", "", 1)}
INPUTS = {"button": _T("Кнопка"), "ttp223": _T("Сенсорна кнопка"), "pir": _T("PIR (рух)"), "encoder": _T("Енкодер"), "joystick": _T("Джойстик (SW)"),
          "hcsr04": "HC-SR04 Echo"}


class SimPanel(QWidget):
    open_monitor = pyqtSignal(str, int, str)
    changed = pyqtSignal()

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.sess = None
        self.inst_installer = None
        self.bufs = [bytearray(), bytearray(), bytearray()]
        self.levels = {}
        self.inputs = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        self.target = QLabel("")
        self.target.setWordWrap(True)
        lay.addWidget(self.target)
        r = QHBoxLayout()
        self.chip = Chip("", "dim")
        r.addWidget(self.chip)
        r.addStretch(1)
        lay.addLayout(r)
        r = QHBoxLayout()
        self.btn_install = PrimaryPushButton(_T("⬇ Встановити емулятор"))
        self.btn_install.clicked.connect(self._install)
        r.addWidget(self.btn_install)
        self.btn_path = PushButton(_T("📂 Шлях…"))
        self.btn_path.setToolTip(_T("Вказати вже встановлений емулятор (qemu-system-xtensa / qemu-system-riscv32 / renode)"))
        self.btn_path.clicked.connect(self._pick_tool)
        r.addWidget(self.btn_path)
        r.addStretch(1)
        lay.addLayout(r)
        self.prog = QProgressBar()
        self.prog.setVisible(False)
        lay.addWidget(self.prog)
        r = QHBoxLayout()
        self.fw = LineEdit()
        self.fw.setPlaceholderText(_T("прошивка: firmware.bin / .elf / .hex або папка збірки"))
        self.fw.editingFinished.connect(self._store_fw)
        r.addWidget(self.fw, 1)
        b = PushButton("📄")
        b.setToolTip(_T("Файл прошивки"))
        b.clicked.connect(lambda: self._pick_fw(False))
        r.addWidget(b)
        b = PushButton("📁")
        b.setToolTip(_T("Папка збірки (.pio/build/<env>, build/, Debug/)"))
        b.clicked.connect(lambda: self._pick_fw(True))
        r.addWidget(b)
        lay.addLayout(r)
        r = QHBoxLayout()
        self.btn_run = PrimaryPushButton(_T("▶ Запустити"))
        self.btn_run.clicked.connect(self.start)
        r.addWidget(self.btn_run)
        self.btn_stop = PushButton(_T("⏹ Стоп"))
        self.btn_stop.clicked.connect(self.stop)
        r.addWidget(self.btn_stop)
        self.btn_restart = PushButton("🔄")
        self.btn_restart.setToolTip(_T("Перезапустити (reset)"))
        self.btn_restart.clicked.connect(lambda: (self.stop(), self.start()))
        r.addWidget(self.btn_restart)
        self.btn_mon = PushButton(_T("📟 У монітор"))
        self.btn_mon.setToolTip(_T("Передати UART у Serial-монітор (графіки, протоколи, розшифровка падінь)"))
        self.btn_mon.clicked.connect(self._to_monitor)
        r.addWidget(self.btn_mon)
        lay.addLayout(r)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        # термінал
        t = QWidget()
        tl = QVBoxLayout(t)
        tl.setContentsMargins(0, 4, 0, 0)
        r = QHBoxLayout()
        self.uart_sel = ComboBox()
        self.uart_sel.currentIndexChanged.connect(self._show_uart)
        r.addWidget(self.uart_sel)
        r.addStretch(1)
        b = PushButton("🧹")
        b.clicked.connect(self._clear_term)
        r.addWidget(b)
        tl.addLayout(r)
        self.term = QPlainTextEdit()
        self.term.setReadOnly(True)
        self.term.setFont(mono_font(9))
        self.term.setMaximumBlockCount(5000)
        tl.addWidget(self.term, 1)
        r = QHBoxLayout()
        self.inp = LineEdit()
        self.inp.setPlaceholderText(_T("надіслати в UART (Enter)"))
        self.inp.returnPressed.connect(self._send)
        r.addWidget(self.inp, 1)
        self.eol = ComboBox()
        for k, v in (("\r\n", "CR+LF"), ("\n", "LF"), ("\r", "CR"), ("", "—")):
            self.eol.addItem(v, userData=k)
        r.addWidget(self.eol)
        tl.addLayout(r)
        self.tabs.addTab(t, "🖥 UART")
        # входи
        w = QWidget()
        il = QVBoxLayout(w)
        il.setContentsMargins(0, 4, 0, 0)
        self.in_hint = QLabel("")
        self.in_hint.setWordWrap(True)
        self.in_hint.setStyleSheet("color: gray; font-size: 11px;")
        il.addWidget(self.in_hint)
        self.in_table = QTableWidget(0, 3)
        self.in_table.setHorizontalHeaderLabels([_T("Вхід"), _T("Пін МК"), _T("Рівень")])
        self.in_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.in_table.verticalHeader().setVisible(False)
        self.in_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        il.addWidget(self.in_table, 1)
        self.tabs.addTab(w, _T("🔘 Входи"))
        # GPIO
        self.gpio = QTableWidget(0, 3)
        self.gpio.setHorizontalHeaderLabels([_T("Пін"), _T("Рівень"), _T("Підключено до")])
        self.gpio.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.gpio.verticalHeader().setVisible(False)
        self.gpio.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.gpio, "📍 GPIO")
        self.log = LogView()
        self.tabs.addTab(self.log, _T("📜 Емулятор"))
        lay.addWidget(self.tabs, 1)
        note = QLabel(_T("Емулюється ядро, flash/RAM, UART, таймери, GPIO. Зовнішні датчики (I2C/SPI), Wi-Fi/BLE, АЦП — "
                      "ні: прошивка побачить «датчик не знайдено». ESP32: стан GPIO експериментальний, входи не керуються."))
        note.setWordWrap(True)
        note.setStyleSheet("color: gray; font-size: 11px;")
        lay.addWidget(note)
        self.refresh()

    # ------------------------------ стан ------------------------------
    def _mcu(self):
        return export._mcu(self.page.scene.project, model)

    def refresh(self):
        """Оновити інформацію про плату/емулятор (виклик при відкритті проєкту / зміні схеми)."""
        inst, part = self._mcu()
        running = self.sess is not None
        t = (self.page.scene.project or {}).get("target") or {}
        if not self.fw.hasFocus() and not running:
            self.fw.setText(t.get("firmware", ""))
        if not part:
            self.target.setText(_T("Додайте в проєкт плату мікроконтролера."))
            self._buttons(False, False)
            self.chip.set(_T("немає плати"), "dim")
            return
        tgt = emulator.target_for(part)
        if not tgt:
            self.target.setText(f"<b>{part['name']}</b>: {emulator.unsupported_reason(part)}")
            self._buttons(False, False)
            self.chip.set(_T("не підтримується"), "warn")
            return
        tool = tgt[0]
        exe = emulator.find_tool(tool)
        self.target.setText(f"<b>{inst['id']} · {part['name']}</b> → {emulator.TOOLS[tool]['title']}" +
                            (f"<br><span style='color:gray'>{exe}</span>" if exe else ""))
        self.btn_install.setVisible(not exe)
        if not running:
            self.chip.set(_T("готово") if exe else _T("емулятор не встановлено"), "ok" if exe else "warn")
        self._buttons(bool(exe), running)
        self._fill_inputs()

    def _buttons(self, can, running):
        self.btn_run.setEnabled(can and not running)
        self.btn_stop.setEnabled(running)
        self.btn_restart.setEnabled(running)
        self.btn_mon.setEnabled(running)
        self.inp.setEnabled(running)

    def _store_fw(self):
        p = self.page.scene.project
        if not p:
            return
        t = p.setdefault("target", {})
        if t.get("firmware") != self.fw.text().strip():
            t["firmware"] = self.fw.text().strip()
            self.changed.emit()

    def _pick_fw(self, folder):
        start = os.path.dirname(self.fw.text()) if self.fw.text() else ""
        if folder:
            p = QFileDialog.getExistingDirectory(self, _T("Папка збірки"), start)
        else:
            p, _ = QFileDialog.getOpenFileName(self, _T("Прошивка"), start, _T("Прошивка (*.bin *.elf *.hex *.axf);;Усі (*)"))
        if p:
            self.fw.setText(p)
            self._store_fw()

    def _pick_tool(self):
        inst, part = self._mcu()
        tgt = emulator.target_for(part) if part else None
        if not tgt:
            return
        p, _ = QFileDialog.getOpenFileName(self, _TF('Виконуваний файл: {0}', emulator.TOOLS[tgt[0]]['exe']))
        if p:
            paths = dict(settings.get("emu_paths") or {})
            paths[tgt[0]] = p
            settings.put(emu_paths=paths)
            self.refresh()

    def _install(self):
        inst, part = self._mcu()
        tgt = emulator.target_for(part) if part else None
        if not tgt or self.inst_installer:
            return
        self.inst_installer = emulator.Installer(tgt[0])
        self.inst_installer.progress.connect(self._inst_progress)
        self.inst_installer.done.connect(self._inst_done)
        self.prog.setVisible(True)
        self.btn_install.setEnabled(False)
        self.inst_installer.start()

    def _inst_progress(self, got, total, text):
        self.prog.setMaximum(total or 0)
        self.prog.setValue(got)
        self.prog.setFormat(_TF('{0} {1:.1f}/{2:.1f} МБ', text, got / 1048576, total / 1048576) if total else text)
        self.chip.set(text[:40], "warn")

    def _inst_done(self, exe, err):
        self.inst_installer = None
        self.prog.setVisible(False)
        self.btn_install.setEnabled(True)
        if err:
            self.log.log(_TF('Встановлення: {0}', err), "err")
            self.chip.set(_T("помилка встановлення"), "err")
            self.tabs.setCurrentWidget(self.log)
        else:
            self.log.log(_TF('Встановлено: {0}', exe), "ok")
        self.refresh()

    # ------------------------------ запуск ------------------------------
    def start(self):
        inst, part = self._mcu()
        if not part:
            return
        self._store_fw()
        for b in self.bufs:
            b.clear()
        self.term.clear()
        self.levels = {}
        self.sess = emulator.EmuSession(part, self.fw.text().strip(), self)
        self.sess.uart.connect(self._on_uart)
        self.sess.log.connect(lambda t, k: self.log.log(t, k))
        self.sess.levels.connect(self._on_levels)
        self.sess.state.connect(self._on_state)
        try:
            self.sess.start()
        except Exception as e:
            self.log.log(str(e), "err")
            self.chip.set(_T("не запустилось"), "err")
            self.tabs.setCurrentWidget(self.log)
            self.sess.stop()
            self.sess = None
            self.refresh()
            return
        self.uart_sel.blockSignals(True)
        self.uart_sel.clear()
        names = ["UART0", "UART1", "UART2"] if self.sess.kind == "qemu" else ["USART1", "USART2", "USART3"]
        for k, n in enumerate(names):
            self.uart_sel.addItem(f"{n} (tcp {self.sess.uart_ports[k]})", userData=k)
        self.uart_sel.blockSignals(False)
        self.tabs.setCurrentIndex(0)
        self._buttons(True, True)
        self._fill_inputs()

    def stop(self):
        if self.sess:
            s, self.sess = self.sess, None
            s.stop()
        self.page.scene.sim = None
        self.page.scene.update()
        self.refresh()

    def _on_state(self, st):
        txt = {"starting": (_T("запуск…"), "warn"), "running": (_T("● працює"), "ok"), "stopped": (_T("зупинено"), "dim")}[st]
        self.chip.set(*txt)
        if st == "stopped" and self.sess:
            self.sess = None
            self.page.scene.sim = None
            self.page.scene.update()
            self.refresh()

    def _on_uart(self, idx, data):
        b = self.bufs[idx]
        b += data
        if len(b) > 400000:
            del b[:100000]
        if idx == (self.uart_sel.currentData() or 0):
            cur = self.term.textCursor()
            cur.movePosition(QTextCursor.MoveOperation.End)
            cur.insertText(data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", ""))
            self.term.setTextCursor(cur)
            self.term.ensureCursorVisible()
        elif not any(self.bufs[k] for k in range(3) if k == (self.uart_sel.currentData() or 0)):
            self.uart_sel.setCurrentIndex(idx)
        n = self.uart_sel.findData(idx)
        if n >= 0 and "●" not in self.uart_sel.itemText(n):
            self.uart_sel.setItemText(n, self.uart_sel.itemText(n) + " ●")

    def _show_uart(self, *_):
        k = self.uart_sel.currentData() or 0
        self.term.setPlainText(bytes(self.bufs[k]).decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", ""))
        self.term.moveCursor(QTextCursor.MoveOperation.End)

    def _clear_term(self):
        self.bufs[self.uart_sel.currentData() or 0].clear()
        self.term.clear()

    def _send(self):
        if self.sess:
            self.sess.write_uart(self.uart_sel.currentData() or 0, (self.inp.text() + self.eol.currentData()).encode())
            self.inp.clear()

    def _to_monitor(self):
        if not self.sess:
            return
        k = self.uart_sel.currentData() or 0
        self.sess.detach_uart(k)
        self.log.log(_TF('UART{0} передано в Serial-монітор (у терміналі панелі він більше не оновлюється)', k), "info")
        t = self.page.scene.project.get("target") or {}
        self.open_monitor.emit(f"socket://127.0.0.1:{self.sess.uart_ports[k]}", 115200, t.get("elf", ""))

    # ------------------------------ GPIO → схема ------------------------------
    @staticmethod
    def _key(part, pin):
        g = pin.get("gpio")
        if part.get("family") == "stm32":
            if isinstance(g, str) and re.match(r"^P[A-K]\d+$", g):
                return g
            m = re.match(r"^(P[A-K]\d+)", pin["name"])
            return m.group(1) if m else None
        return g if isinstance(g, int) else None

    def _on_levels(self, lv):
        self.levels = lv
        p = self.page.scene.project
        inst, part = self._mcu()
        if not part:
            return
        ns = model.nets(p)
        pins = {}
        net_lv = {}
        for k, n in enumerate(ns):
            for r in n["pins"]:
                if r[0] == inst["id"]:
                    key = self._key(part, part["pins"][r[1]])
                    if key is not None and key in lv and part["pins"][r[1]]["kind"] not in ("power", "gnd"):
                        net_lv[k] = lv[key]
        mcu_pins = {}
        for i, pn in enumerate(part["pins"]):
            key = self._key(part, pn)
            if key is not None and key in lv and pn["kind"] not in ("power", "gnd"):
                mcu_pins[i] = lv[key]
        for k, v in net_lv.items():
            for r in ns[k]["pins"]:
                pins.setdefault(r[0], {})[r[1]] = v
        pins.setdefault(inst["id"], {}).update({i: v for i, v in mcu_pins.items() if (inst["id"], i) in
                                                {r for n in ns for r in n["pins"]}})
        net_of = {r: k for k, n in enumerate(ns) for r in n["pins"]}
        glow = {}
        for it in p["instances"]:
            pt = model.part_of(p, it)
            pid = pt.get("id", "")
            if pt.get("derive") == "led":
                a = next((i for i, q in enumerate(pt["pins"]) if q["kind"] == "in"), None)
                c = next((i for i, q in enumerate(pt["pins"]) if q["kind"] == "gnd"), None)
                ka, kc = net_of.get((it["id"], a)), net_of.get((it["id"], c))
                on = (ka in net_lv and net_lv[ka] == 1 and (kc is None or ns[kc]["kind"] == "gnd" or net_lv.get(kc) == 0)) or \
                     (ka is not None and ns[ka]["kind"] == "power" and net_lv.get(kc) == 0)
                if on:
                    col = (it.get("params") or {}).get("color", "red")
                    glow[it["id"]] = (LED_COLORS.get(col, "#ef4444"), "💡")
            elif pid in ACTUATORS:
                col, label, active = ACTUATORS[pid]
                for i, q in enumerate(pt["pins"]):
                    k = net_of.get((it["id"], i))
                    if q["kind"] == "in" and k in net_lv and net_lv[k] == active:
                        glow[it["id"]] = (col, label or "ON")
                        break
        # вбудований світлодіод плати (особливості: «LED …: GPIO2» / «PC13»)
        for a, b in part.get("features", []):
            if "LED" in a.upper() or _T("світлодіод") in a.lower():
                m = re.search(r"GPIO\s*(\d+)|\b(P[A-K]\d+)\b", f"{a} {b}")
                if m:
                    key = int(m.group(1)) if m.group(1) else m.group(2)
                    if key in lv:
                        on = lv[key] == (0 if key == "PC13" else 1)
                        if on:
                            glow[inst["id"]] = ("#38bdf8", f"💡 LED {key}")
        self.page.scene.sim = {"pins": pins, "glow": glow}
        for c in self.page.scene.comps.values():
            c.update()
        self._fill_gpio(part, inst, ns, net_of)

    def _fill_gpio(self, part, inst, ns, net_of):
        rows = []
        for i, pn in enumerate(part["pins"]):
            key = self._key(part, pn)
            if key is None or key not in self.levels or pn["kind"] in ("power", "gnd"):
                continue
            k = net_of.get((inst["id"], i))
            to = ""
            if k is not None:
                to = ", ".join(model.pin_title(self.page.scene.project, r) for r in ns[k]["pins"] if r[0] != inst["id"])
            if not to and not self.levels[key]:
                continue
            rows.append((pn["name"], self.levels[key], to))
        self.gpio.setRowCount(len(rows))
        for r, (n, v, to) in enumerate(rows):
            self.gpio.setItem(r, 0, QTableWidgetItem(n))
            it = QTableWidgetItem("HIGH" if v else "LOW")
            it.setForeground(QColor(kind_color("ok") if v else "#64748b"))
            self.gpio.setItem(r, 1, it)
            self.gpio.setItem(r, 2, QTableWidgetItem(to))

    # ------------------------------ входи ------------------------------
    def _fill_inputs(self):
        p = self.page.scene.project
        inst, part = self._mcu()
        self.in_table.setRowCount(0)
        if not part:
            return
        ns = model.nets(p)
        ok = self.sess is not None and self.sess.kind == "renode"
        self.in_hint.setText(_T("Натискайте, щоб подати рівень на вхід МК (кнопка з INPUT_PULLUP: натиснута = 0).")
                             if part.get("family") == "stm32" else
                             _T("Керування входами доступне лише для STM32 (Renode). У QEMU ESP32 входи GPIO не емулюються."))
        rows = []
        for it in p["instances"]:
            pt = model.part_of(p, it)
            if library.is_mcu(pt):
                continue
            pid = pt.get("id", "")
            if pid not in INPUTS:
                continue
            for i, q in enumerate(pt["pins"]):
                for n in ns:
                    if (it["id"], i) in n["pins"]:
                        for r in n["pins"]:
                            if r[0] == inst["id"]:
                                key = self._key(part, part["pins"][r[1]])
                                if key is not None and part["pins"][r[1]]["kind"] not in ("power", "gnd"):
                                    rows.append((f"{it['id']} · {INPUTS[pid]} ({q['name']})", key, pid))
        self.in_table.setRowCount(len(rows))
        for r, (name, key, pid) in enumerate(rows):
            self.in_table.setItem(r, 0, QTableWidgetItem(name))
            self.in_table.setItem(r, 1, QTableWidgetItem(str(key)))
            default = 1 if pid == "button" else 0
            lvl = self.inputs.get(key, default)
            b = PushButton(("● 1 (HIGH)" if lvl else "○ 0 (LOW)") + (_T("  — натиснута") if pid == "button" and not lvl else ""))
            b.setEnabled(ok)
            b.clicked.connect(lambda _=False, k=key, d=default: self._toggle_input(k, d))
            self.in_table.setCellWidget(r, 2, b)
        self.in_table.resizeColumnToContents(1)

    def _toggle_input(self, key, default):
        lvl = 1 - self.inputs.get(key, default)
        if self.sess and self.sess.set_input(key, lvl):
            self.inputs[key] = lvl
            self.log.log(_TF('Вхід {0} ← {1}', key, lvl), "info")
        self._fill_inputs()

    def shutdown(self):
        if self.inst_installer:
            self.inst_installer.stop()
            self.inst_installer.wait(2000)
        self.stop()
