"""STM32: прошивка через вбудований UART-загрузчик (без утиліт), ST-Link/SWD (CubeProgrammer / st-flash /
OpenOCD) або USB DFU (dfu-util). Визначення чипа, верифікація, бекап, зняття захисту."""
from core.i18n import _T, _TF
import os
import re
import tempfile
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QScrollArea, QFrame, QFileDialog, QGridLayout, QHBoxLayout, QMessageBox, QProgressBar,
                             QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout, QWidget, QInputDialog, QButtonGroup)
from qfluentwidgets import (FluentIcon as FIF, BodyLabel, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PrimaryPushButton, PushButton, SegmentedWidget)

from core.app_settings import settings
from core.theme import color
from core.ui import (Card, LogView, PageHeader, StatusBadge, field, human_size, kind_color, mono_font, parse_int,
                     set_secondary)
from serial_tools.ports import PortWatcher, list_usb_noserial
from serial_tools.serial_io import make_serial, open_error_hint
from .common import FirmwareJob, PortLease, PortPicker, find_tool, load_image, run_tool
from .stm32_bootloader import BOOT_MODES, DEVICES, FLASH_BASE, BootloaderError, Stm32Bootloader

OPENOCD_TARGETS = ["stm32f0x", "stm32f1x", "stm32f2x", "stm32f3x", "stm32f4x", "stm32f7x", "stm32g0x", "stm32g4x",
                   "stm32h7x", "stm32l0", "stm32l1", "stm32l4x", "stm32l5x", "stm32u5x", "stm32wbx", "stm32wlx",
                   "stm32c0x", "stm32h5x"]
PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s?%")


def pct_parser(job, text):
    m = PCT_RE.search(text)
    if m:
        v = float(m.group(1))
        if 0 <= v <= 100:
            job.progress(int(v), text.strip()[:60])
            return "[" in text or "=" in text or "#" in text   # рядок-прогресбар не дублюємо в лог
    return False


class Stm32Page(QWidget):
    open_monitor = pyqtSignal(str, int)
    open_designer = pyqtSignal()
    notify = pyqtSignal(str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.job = None
        self._lease = None
        self.last_info = None
        self.tools = {}
        self.setAcceptDrops(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        hdr = PageHeader("🔷", "STM32", _T("UART-загрузчик (вбудований, без утиліт) · ST-Link / SWD · USB DFU"))
        self.chip_state = StatusBadge(_T("Чип не визначено"), "neutral")
        b_design = PushButton(FIF.LAYOUT, _T("Конструктор плат"))
        b_design.setToolTip(_T("Проєкт підключень: розпіновка плати, датчики, дроти, pins.h"))
        b_design.clicked.connect(self.open_designer)
        hdr.right.addWidget(self.chip_state, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr.right.addWidget(b_design, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hdr)

        # ---------------- файл прошивки (спільне) ----------------
        fcard = Card()
        fr = QHBoxLayout()
        self.file_edit = LineEdit()
        self.file_edit.setPlaceholderText(_T("firmware.bin або firmware.hex (можна перетягнути)"))
        self.file_edit.setText(settings.get("stm32_last_file") or "")
        self.file_edit.textChanged.connect(self._file_changed)
        fr.addLayout(field(_T("Файл прошивки"), self.file_edit), 4)
        b = PushButton(FIF.FOLDER, _T("Обрати…"))
        b.clicked.connect(self.pick_file)
        fr.addLayout(field(" ", b))
        self.addr_edit = LineEdit()
        self.addr_edit.setText(settings.get("stm32_address") or "0x08000000")
        self.addr_edit.setFixedWidth(130)
        self.addr_edit.setToolTip(_T("Початкова адреса для .bin (для .hex адреси беруться з файлу)"))
        fr.addLayout(field(_T("Адреса (.bin)"), self.addr_edit))
        fcard.body.addLayout(fr)
        self.file_info = set_secondary(CaptionLabel(""))
        fcard.body.addWidget(self.file_info)
        root.addWidget(fcard)

        self.seg = SegmentedWidget()
        self.stack = QStackedWidget()
        for key, title, w in (("uart", _T("UART-загрузчик"), self._build_uart()),
                              ("swd", "ST-Link / SWD", self._build_swd()),
                              ("dfu", "USB DFU", self._build_dfu())):
            self.stack.addWidget(w)
            self.seg.addItem(routeKey=key, text=title,
                             onClick=lambda *_, k=key: self._switch(k))
        root.addWidget(self.seg)

        split = QSplitter(Qt.Orientation.Horizontal)
        _sc = QScrollArea()
        _sc.setWidgetResizable(True)
        _sc.setFrameShape(QFrame.Shape.NoFrame)
        _sc.setWidget(self.stack)
        _sc.setMinimumWidth(380)
        split.addWidget(_sc)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        info = Card(_T("Чип"))
        self.info_lbl = BodyLabel(_T("Натисніть «Визначити»"))
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.body.addWidget(self.info_lbl)
        rl.addWidget(info)
        pr = QHBoxLayout()
        pr.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        pr.addWidget(self.progress, 1)
        self.job_state = StatusBadge(_T("Очікування"), "neutral")
        pr.addWidget(self.job_state)
        self.btn_cancel = PushButton(FIF.CLOSE, _T("Скасувати"))
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(lambda: self.job and self.job.cancel())
        pr.addWidget(self.btn_cancel)
        rl.addLayout(pr)
        self.log = LogView()
        self.log.setPlaceholderText(_T("Тут з'явиться хід операцій: визначення чипа, стирання, запис, перевірка…"))
        rl.addWidget(self.log, 1)
        split.addWidget(right)
        split.setSizes([560, 760])
        # бажана висота тіла не роздуває сторінку (інакше на 1366×768 з'являється прокрутка) — лише мінімум
        split.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        split.setMinimumHeight(320)
        root.addWidget(split, 1)

        backend = settings.get("stm32_backend") or "uart"
        self.seg.setCurrentItem(backend)
        self._switch(backend)
        self._file_changed()
        self.refresh_tools()

    # =============================== UI ===============================
    def _build_uart(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 6, 0)
        c = Card(_T("Підключення через USB-UART"), _T("USART1: PA9 (TX) → RX адаптера, PA10 (RX) ← TX адаптера, GND. "
                                              "BOOT0 = 1 і RESET — чип у загрузчику. Формат 8E1."))
        g = QGridLayout()
        self.u_port = PortPicker("stm32")
        g.addLayout(field(_T("Порт"), self.u_port), 0, 0, 1, 2)
        self.u_baud = EditableComboBox()
        self.u_baud.addItems(["115200", "57600", "38400", "19200", "9600", "230400", "460800"])
        self.u_baud.setText(str(settings.get("stm32_baud")))
        g.addLayout(field(_T("Швидкість"), self.u_baud), 1, 0)
        self.u_boot = ComboBox()
        for k, v in BOOT_MODES.items():
            self.u_boot.addItem(v, userData=k)
        self.u_boot.setCurrentIndex(list(BOOT_MODES).index(settings.get("stm32_boot_ctrl") or "none"))
        self.u_boot.currentIndexChanged.connect(lambda: settings.put(stm32_boot_ctrl=self.u_boot.currentData()))
        g.addLayout(field("BOOT0 / RESET", self.u_boot), 1, 1)
        self.u_inv = CheckBox(_T("Інвертувати BOOT0 (є транзистор)"))
        g.addWidget(self.u_inv, 2, 0, 1, 2)
        c.body.addLayout(g)
        lay.addWidget(c)

        o = Card(_T("Параметри"))
        self.u_erase = ComboBox()
        self.u_erase.addItem(_T("Стерти всю flash (mass erase)"), userData="mass")
        self.u_erase.addItem(_T("Не стирати"), userData="none")
        o.body.addLayout(field(_T("Стирання перед записом"), self.u_erase))
        self.u_verify = CheckBox(_T("Перевірити після запису (читання назад)"))
        self.u_verify.setChecked(bool(settings.get("stm32_verify")))
        self.u_verify.toggled.connect(lambda v: settings.put(stm32_verify=v))
        o.body.addWidget(self.u_verify)
        self.u_go = CheckBox(_T("Запустити програму після прошивки"))
        self.u_go.setChecked(True)
        o.body.addWidget(self.u_go)
        self.u_monitor = CheckBox(_T("Відкрити Serial-монітор після прошивки (115200 8N1)"))
        o.body.addWidget(self.u_monitor)

        a = Card(_T("Дії"))
        grid = QGridLayout()
        self.u_buttons = []
        items = [(FIF.SEARCH, _T("Визначити чип"), self.uart_detect, True), (FIF.SEND, _T("Прошити"), self.uart_flash, True),
                 (FIF.ERASE_TOOL, _T("Стерти все"), self.uart_erase, False),
                 (FIF.SAVE, _T("Бекап flash → файл"), self.uart_read, False),
                 (FIF.PLAY, _T("Запустити (Go)"), self.uart_go, False),
                 (FIF.VPN, _T("Зняти захист читання"), self.uart_unprotect, False),
                 (FIF.VPN, _T("Зняти захист запису"), self.uart_wunprotect, False)]
        for i, (ic, t, fn, primary) in enumerate(items):
            b = PrimaryPushButton(ic, t) if primary else PushButton(ic, t)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
            self.u_buttons.append(b)
        a.body.addLayout(grid)
        # дії — одразу під підключенням, щоб «Прошити» було видно без прокрутки
        lay.addWidget(a)
        lay.addWidget(o)
        lay.addStretch(1)
        return w

    def _build_swd(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 6, 0)
        c = Card(_T("Програматор ST-Link (SWD)"), _T("Використовується встановлена утиліта. Підтримуються "
                                             "STM32CubeProgrammer CLI, stlink (st-flash) і OpenOCD."))
        self.s_tool = ComboBox()
        self.s_tool.currentIndexChanged.connect(self._update_cmd_preview)
        c.body.addLayout(field(_T("Утиліта"), self.s_tool))
        self.s_tools_lbl = set_secondary(CaptionLabel(""))
        self.s_tools_lbl.setWordWrap(True)
        c.body.addWidget(self.s_tools_lbl)
        self.s_target = ComboBox()
        self.s_target.addItems(OPENOCD_TARGETS)
        self.s_target.setCurrentText("stm32f4x")
        self.s_target.currentIndexChanged.connect(self._update_cmd_preview)
        c.body.addLayout(field(_T("Ціль OpenOCD"), self.s_target))
        self.s_freq = ComboBox()
        self.s_freq.addItems([_T("за замовчуванням"), "4000", "1800", "950", "480", "100"])
        c.body.addLayout(field(_T("Частота SWD, кГц (CubeProgrammer/OpenOCD)"), self.s_freq))
        self.s_ur = CheckBox(_T("Connect under reset (якщо чип «спить» / SWD вимкнено)"))
        c.body.addWidget(self.s_ur)
        self.s_verify = CheckBox(_T("Перевірити після запису"))
        self.s_verify.setChecked(True)
        c.body.addWidget(self.s_verify)
        self.s_cmd = set_secondary(CaptionLabel(""))
        self.s_cmd.setFont(mono_font(9))
        self.s_cmd.setWordWrap(True)
        self.s_cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c.body.addWidget(self.s_cmd)
        for wdg in (self.s_ur, self.s_verify):
            wdg.toggled.connect(self._update_cmd_preview)
        a = Card(_T("Дії"))
        grid = QGridLayout()
        self.s_buttons = []
        for i, (ic, t, fn, primary) in enumerate(((FIF.SEARCH, _T("Знайти програматор / чип"), self.swd_probe, True),
                                                  (FIF.SEND, _T("Прошити"), self.swd_flash, True),
                                                  (FIF.ERASE_TOOL, _T("Стерти все"), self.swd_erase, False),
                                                  (FIF.UPDATE, "Reset", self.swd_reset, False))):
            b = PrimaryPushButton(ic, t) if primary else PushButton(ic, t)
            b.clicked.connect(fn)
            grid.addWidget(b, i // 2, i % 2)
            self.s_buttons.append(b)
        a.body.addLayout(grid)
        b = PushButton(FIF.SYNC, _T("Перевірити утиліти ще раз"))
        b.clicked.connect(self.refresh_tools)
        a.body.addWidget(b)
        # дії — над довгою карткою налаштувань, щоб «Прошити» було видно без прокрутки
        lay.addWidget(a)
        lay.addWidget(c)
        lay.addStretch(1)
        return w

    def _build_dfu(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 6, 0)
        c = Card(_T("USB DFU (вбудований USB-загрузчик)"), _T("Для чипів з USB (F0x2, F4, F7, G4, H7, L4…): BOOT0=1, "
                                                     "підключіть USB → пристрій 0483:DF11. Потрібен dfu-util."))
        self.d_tool_lbl = BodyLabel("")
        self.d_tool_lbl.setWordWrap(True)
        c.body.addWidget(self.d_tool_lbl)
        self.d_alt = LineEdit()
        self.d_alt.setText("0")
        self.d_alt.setFixedWidth(80)
        self.d_alt.setToolTip("Alt setting: 0 — Internal Flash")
        c.body.addLayout(field("Alt (0 = Internal Flash)", self.d_alt))
        self.d_leave = CheckBox(_T("Вийти з DFU і запустити програму (:leave)"))
        self.d_leave.setChecked(True)
        c.body.addWidget(self.d_leave)
        self.d_mass = CheckBox(_T("Масове стирання перед записом (:mass-erase, потрібен dfu-util ≥ 0.10)"))
        c.body.addWidget(self.d_mass)
        lay.addWidget(c)
        a = Card(_T("Дії"))
        grid = QGridLayout()
        self.d_buttons = []
        for i, (ic, t, fn, primary) in enumerate(((FIF.SEARCH, _T("Знайти DFU-пристрої"), self.dfu_list, True),
                                                  (FIF.SEND, _T("Прошити"), self.dfu_flash, True))):
            b = PrimaryPushButton(ic, t) if primary else PushButton(ic, t)
            b.clicked.connect(fn)
            grid.addWidget(b, 0, i)
            self.d_buttons.append(b)
        a.body.addLayout(grid)
        lay.addWidget(a)
        lay.addStretch(1)
        return w

    def _switch(self, key):
        idx = {"uart": 0, "swd": 1, "dfu": 2}[key]
        self.stack.setCurrentIndex(idx)
        settings.put(stm32_backend=key)

    def refresh_tools(self):
        self.tools = {name: find_tool(exe) for name, exe in (("cubeprog", "STM32_Programmer_CLI"), ("stflash", "st-flash"),
                                                              ("stinfo", "st-info"), ("openocd", "openocd"),
                                                              ("dfuutil", "dfu-util"))}
        self.s_tool.blockSignals(True)
        self.s_tool.clear()
        for key, title in (("cubeprog", "STM32CubeProgrammer CLI"), ("stflash", "stlink (st-flash)"), ("openocd", "OpenOCD")):
            if self.tools.get(key):
                self.s_tool.addItem(title, userData=key)
        self.s_tool.blockSignals(False)
        found = [f"✔ {k}: {v}" for k, v in self.tools.items() if v]
        missing = [k for k, v in self.tools.items() if not v and k != "dfuutil"]
        txt = "<br>".join(found) if found else ""
        if not any(self.tools.get(k) for k in ("cubeprog", "stflash", "openocd")):
            txt += ("<br>" if txt else "") + (_T("<b>Жодної SWD-утиліти не знайдено.</b> Встановіть одну: STM32CubeProgrammer (st.com), "
                    "stlink-tools (<code>sudo apt install stlink-tools</code>) або OpenOCD "
                    "(<code>sudo apt install openocd</code>)."))
        self.s_tools_lbl.setText(txt)
        for b in self.s_buttons:
            b.setEnabled(self.s_tool.count() > 0)
        d = self.tools.get("dfuutil")
        self.d_tool_lbl.setText(f"✔ dfu-util: {d}" if d else
                                _T("✖ dfu-util не знайдено (Linux: sudo apt install dfu-util; Windows: dfu-util + драйвер WinUSB через Zadig)"))
        for b in self.d_buttons:
            b.setEnabled(bool(d))
        self._update_cmd_preview()

    # =============================== файл ===============================
    def pick_file(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Прошивка STM32"), os.path.dirname(self.file_edit.text()),
                                              _T("Прошивка (*.bin *.hex *.ihex);;Усі (*)"))
        if path:
            self.file_edit.setText(path)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile() and os.path.isfile(u.toLocalFile()):
                self.file_edit.setText(u.toLocalFile())
                break

    def _set_file_info(self, text):
        self.file_info.setText(text)
        self.file_info.setVisible(bool(text))

    def _file_changed(self, *_):
        p = self.file_edit.text().strip()
        settings.put(stm32_last_file=p)
        if not p:
            self._set_file_info("")
            return
        if not os.path.isfile(p):
            self._set_file_info(_T("⚠ Файл не знайдено"))
            return
        try:
            segs = self.segments()
            total = sum(len(d) for _, d in segs)
            ranges = ", ".join(f"0x{a:08X}–0x{a + len(d) - 1:08X}" for a, d in segs[:4])
            more = f" (+{len(segs) - 4})" if len(segs) > 4 else ""
            self._set_file_info(_TF('{0} · {1} сегмент(и): {2}{3}', human_size(total), len(segs), ranges, more))
        except Exception as e:
            self._set_file_info(f"⚠ {e}")
        self._update_cmd_preview()

    def segments(self):
        addr = parse_int(self.addr_edit.text(), FLASH_BASE)
        settings.put(stm32_address=self.addr_edit.text().strip())
        return load_image(self.file_edit.text().strip(), addr)

    def _need_file(self):
        p = self.file_edit.text().strip()
        if not p or not os.path.isfile(p):
            QMessageBox.warning(self, "STM32", _T("Оберіть файл прошивки (.bin або .hex)."))
            return None
        try:
            segs = self.segments()
        except Exception as e:
            QMessageBox.warning(self, "STM32", str(e))
            return None
        if self.last_info and self.last_info.get("flash_kb"):
            end = max(a + len(d) for a, d in segs)
            limit = FLASH_BASE + self.last_info["flash_kb"] * 1024
            if any(FLASH_BASE <= a < limit for a, _ in segs) and end > limit:
                if QMessageBox.question(self, _T("Розмір"), _TF('Прошивка закінчується на 0x{0:08X}, а flash чипа — {1} КБ (до 0x{2:08X}). Продовжити?', end, self.last_info['flash_kb'], limit)) \
                        != QMessageBox.StandardButton.Yes:
                    return None
        return segs

    # =============================== запуск ===============================
    def _start(self, title, fn, port=None, on_ok=None):
        if self.job:
            return
        if port:
            self._lease = PortLease(port).__enter__()
        self.job = FirmwareJob(fn, title)
        self.job.line.connect(self.log.log)
        self.job.progress_changed.connect(self._on_progress)
        self.job.finished_ok.connect(lambda r: self._done(True, r, on_ok))
        self.job.failed.connect(lambda m: self._done(False, m, None))
        self._busy(True)
        self.job_state.set(title + "…", "accent")
        self.log.log(f"▶ {title}", "sys")
        self.progress.setValue(0)
        self._t0 = time.time()
        self.job.start()

    def _on_progress(self, pct, label):
        if pct < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)
        self.progress.setFormat(f"%p%  {label}" if label else "%p%")

    def _busy(self, on):
        for b in self.u_buttons + self.s_buttons + self.d_buttons:
            b.setEnabled(not on)
        self.btn_cancel.setEnabled(on)
        if not on:
            self.refresh_tools()

    def _done(self, ok, res, on_ok):
        if self.job:
            self.job.wait(3000)
        self.job = None
        self._busy(False)
        self.progress.setRange(0, 100)
        dt = time.time() - getattr(self, "_t0", time.time())
        if ok:
            self.job_state.set(_T("Готово"), "success")
            self.log.log(_TF('✔ Готово за {0:.1f} с', dt), "ok")
            if on_ok:
                try:
                    on_ok(res)
                except Exception as e:
                    self.log.log(str(e), "err")
        else:
            self.progress.setFormat(_T("помилка"))
            self.job_state.set(_T("Помилка"), "danger")
            self.log.log(f"✖ {res}", "err")
        if self._lease:
            lease, self._lease = self._lease, None
            lease.__exit__(None, None, None)

    def _show_info(self, info):
        self.last_info = info
        rows = [f"<b>{info['name']}</b>", f"PID: 0x{info['pid']:03X}"]
        if info.get("flash_kb"):
            rows.append(_TF('Flash: {0} КБ', info['flash_kb']))
        if info.get("uid"):
            rows.append(f"UID: {info['uid']}")
        if info.get("bootloader"):
            rows.append(_TF('Загрузчик: v{0}', info['bootloader']))
        if info.get("rdp"):
            rows.append(f"<span style='color:{kind_color('err')}'>"
                        + _T("Увімкнено захист читання (RDP). Читання недоступне; «Зняти захист читання» зітре всю flash.")
                        + "</span>")
        if info.get("commands"):
            rows.append(f"<span style='color:{color('text_secondary')}'>" + _T("Команди: ") + ", ".join(info["commands"])
                        + "</span>")
        if info.get("raw"):
            rows.append(f"<pre>{info['raw']}</pre>")
        self.info_lbl.setText("<br>".join(rows))
        self.chip_state.set(info['name'], "ok")
        if info.get("family") and info["family"] in OPENOCD_TARGETS:
            self.s_target.setCurrentText(info["family"])
        self.notify.emit(_T("STM32 визначено"), info["name"], "info")

    # =============================== UART ===============================
    def _uart_session(self, job, body):
        port = self.u_port.port()
        baud = parse_int(self.u_baud.text(), 115200)
        mode = self.u_boot.currentData()
        inv = self.u_inv.isChecked()
        job.log(_TF('Відкриваю {0} @ {1} 8E1', port, baud))
        try:
            ser = make_serial(port, baud, 8, "E", 1, timeout=0.1, dtr=False, rts=False)
        except Exception as e:
            raise RuntimeError(open_error_hint(e))
        try:
            bl = Stm32Bootloader(ser)
            if mode != "none":
                job.log(_TF('Вхід у загрузчик: {0}', BOOT_MODES[mode]))
            bl.enter_bootloader(mode, inv)
            bl.sync()
            job.log(_T("Синхронізовано з загрузчиком"), "ok")
            bl.get()
            return body(bl, mode, inv)
        finally:
            ser.close()

    def _uart_port(self):
        port = self.u_port.port()
        if not port:
            QMessageBox.warning(self, "STM32", _T("Оберіть порт."))
        settings.put(stm32_baud=parse_int(self.u_baud.text(), 115200))
        return port

    def uart_detect(self):
        port = self._uart_port()
        if not port:
            return

        def work(job):
            def body(bl, mode, inv):
                info = bl.identify()
                job.log(_TF('Чип: {0} (PID 0x{1:03X})', info['name'], info['pid']), "ok")
                if mode != "none":
                    bl.leave_bootloader(mode, inv)
                return info
            return self._uart_session(job, body)
        self._start(_T("Визначення STM32 (UART)"), work, port, on_ok=self._show_info)

    def uart_flash(self):
        port = self._uart_port()
        segs = self._need_file() if port else None
        if not segs:
            return
        erase = self.u_erase.currentData()
        verify = self.u_verify.isChecked()
        go = self.u_go.isChecked()
        monitor = self.u_monitor.isChecked()

        def work(job):
            def body(bl, mode, inv):
                info = bl.identify()
                job.log(_TF('Чип: {0}', info['name']) + (_TF(', flash {0} КБ', info['flash_kb']) if info.get("flash_kb") else ""), "ok")
                if info.get("rdp"):
                    raise BootloaderError(_T("Увімкнено захист читання (RDP). Спершу «Зняти захист читання»."))
                if erase == "mass":
                    job.progress(-1, _T("Стирання…"))
                    job.log(_T("Масове стирання flash…"))
                    bl.mass_erase()
                    job.log(_T("Стерто"), "ok")
                total = sum(len(d) for _, d in segs)
                job.log(_TF('Запис {0}…', human_size(total)))
                t0 = time.time()
                bl.write_image(segs, progress=job.progress, cancel=lambda: job.cancelled)
                dt = max(0.01, time.time() - t0)
                job.log(_TF('Записано за {0:.1f} с ({1}/с)', dt, human_size(total / dt)), "ok")
                if verify:
                    bl.verify_image(segs, progress=job.progress, cancel=lambda: job.cancelled)
                    job.log(_T("Верифікація пройдена"), "ok")
                if go:
                    if mode != "none":
                        bl.leave_bootloader(mode, inv)
                        job.log(_T("Reset з BOOT0=0 — програма запущена"), "ok")
                    else:
                        start = segs[0][0] if segs[0][0] >= FLASH_BASE else FLASH_BASE
                        bl.go(start)
                        job.log(_TF('Go 0x{0:08X} — програма запущена (після наступного RESET з BOOT0=1 знову стартує загрузчик)', start), "ok")
                return info
            return self._uart_session(job, body)

        def ok(info):
            self._show_info(info)
            self.chip_state.set(_T("Прошито"), "ok")
            self.notify.emit(_T("STM32 прошито"), _TF('{0} через {1}', info['name'], port), "online")
            if monitor:
                QTimer.singleShot(400, lambda: self.open_monitor.emit(port, 115200))
        self._start(_T("Прошивка STM32 (UART)"), work, port, on_ok=ok)

    def uart_erase(self):
        port = self._uart_port()
        if not port or QMessageBox.question(self, _T("Стерти"), _T("Стерти всю flash STM32?")) != QMessageBox.StandardButton.Yes:
            return

        def work(job):
            def body(bl, mode, inv):
                job.progress(-1, _T("Стирання…"))
                bl.mass_erase()
                job.log(_T("Flash стерто"), "ok")
            return self._uart_session(job, body)
        self._start(_T("Стирання STM32"), work, port)

    def uart_read(self):
        port = self._uart_port()
        if not port:
            return
        default = f"{self.last_info['flash_kb']}K" if self.last_info and self.last_info.get("flash_kb") else "64K"
        size, ok = QInputDialog.getText(self, _T("Бекап"), _T("Скільки зчитати з 0x08000000 (напр. 64K, 0x20000):"), text=default)
        n = parse_int(size) if ok else None
        if not n:
            return
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти"), time.strftime("stm32_flash_%Y%m%d_%H%M.bin"), "*.bin")
        if not path:
            return

        def work(job):
            def body(bl, mode, inv):
                data = bl.read_range(FLASH_BASE, n, progress=job.progress, cancel=lambda: job.cancelled)
                with open(path, "wb") as f:
                    f.write(data)
                job.log(_TF('Збережено {0} у {1}', human_size(len(data)), path), "ok")
            return self._uart_session(job, body)
        self._start(_T("Зчитування flash STM32"), work, port)

    def uart_go(self):
        port = self._uart_port()
        if not port:
            return
        addr = parse_int(self.addr_edit.text(), FLASH_BASE)

        def work(job):
            def body(bl, mode, inv):
                if mode != "none":
                    bl.leave_bootloader(mode, inv)
                    job.log(_T("Reset з BOOT0=0"), "ok")
                else:
                    bl.go(addr)
                    job.log(f"Go 0x{addr:08X}", "ok")
            return self._uart_session(job, body)
        self._start(_T("Запуск програми"), work, port)

    def uart_unprotect(self):
        port = self._uart_port()
        if not port or QMessageBox.warning(
                self, _T("Зняти захист читання"), _T("Readout Unprotect ЗІТРЕ ВСЮ FLASH і зніме RDP. Продовжити?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return

        def work(job):
            def body(bl, mode, inv):
                job.progress(-1, _T("Стирання…"))
                bl.readout_unprotect()
                job.log(_T("RDP знято, flash стерто. Чип перезавантажився — повторно увійдіть у загрузчик."), "ok")
            return self._uart_session(job, body)
        self._start(_T("Зняття захисту читання"), work, port)

    def uart_wunprotect(self):
        port = self._uart_port()
        if not port:
            return

        def work(job):
            def body(bl, mode, inv):
                bl.write_unprotect()
                job.log(_T("Захист запису знято. Чип перезавантажився."), "ok")
            return self._uart_session(job, body)
        self._start(_T("Зняття захисту запису"), work, port)

    # =============================== SWD ===============================
    def _swd_argv(self, action):
        tool = self.s_tool.currentData()
        path_file = self.file_edit.text().strip()
        is_hex = path_file.lower().endswith((".hex", ".ihex"))
        addr = self.addr_edit.text().strip() or "0x08000000"
        freq = self.s_freq.currentText()
        freq = None if not freq.isdigit() else freq
        if tool == "cubeprog":
            exe = self.tools["cubeprog"]
            conn = ["-c", "port=SWD"] + (["mode=UR"] if self.s_ur.isChecked() else []) + (["freq=" + freq] if freq else [])
            if action == "probe":
                return [exe] + conn
            if action == "erase":
                return [exe] + conn + ["-e", "all"]
            if action == "reset":
                return [exe] + conn + ["-rst"]
            argv = [exe] + conn + ["-w", path_file] + ([] if is_hex else [addr])
            if self.s_verify.isChecked():
                argv.append("-v")
            return argv + ["-rst"]
        if tool == "stflash":
            exe = self.tools["stflash"]
            ur = ["--connect-under-reset"] if self.s_ur.isChecked() else []
            if action == "probe":
                return [self.tools.get("stinfo") or "st-info", "--probe"]
            if action == "erase":
                return [exe] + ur + ["erase"]
            if action == "reset":
                return [exe] + ur + ["reset"]
            if is_hex:
                return [exe] + ur + ["--reset", "--format", "ihex", "write", path_file]
            return [exe] + ur + ["--reset", "write", path_file, addr]
        if tool == "openocd":
            exe = self.tools["openocd"]
            tgt = self.s_target.currentText()
            base = [exe, "-f", "interface/stlink.cfg"]
            if freq:
                base += ["-c", f"adapter speed {freq}"]
            if self.s_ur.isChecked():
                base += ["-c", "reset_config srst_only srst_nogate connect_assert_srst"]
            base += ["-f", f"target/{tgt}.cfg"]
            if action == "probe":
                return base + ["-c", "init; reset halt; flash probe 0; flash info 0; reset run; shutdown"]
            if action == "erase":
                return base + ["-c", f"init; reset halt; {tgt} mass_erase 0; reset run; shutdown"]
            if action == "reset":
                return base + ["-c", "init; reset run; shutdown"]
            fpath = path_file.replace("\\", "/")
            prog = f"program {{{fpath}}}" + (" verify" if self.s_verify.isChecked() else "") + " reset exit"
            if not is_hex:
                prog += f" {addr}"
            return base + ["-c", prog]
        return None

    def _update_cmd_preview(self, *_):
        if not hasattr(self, "s_cmd"):
            return
        argv = self._swd_argv("flash") if self.s_tool.count() else None
        self.s_cmd.setText((_T("Команда прошивки:\n") + " ".join(argv)) if argv else "")

    def _swd_run(self, action, title, need_file=False):
        argv = self._swd_argv(action)
        if not argv:
            QMessageBox.warning(self, "SWD", _T("Немає утиліти для ST-Link."))
            return
        if need_file and not self._need_file():
            return
        tool = self.s_tool.currentData()

        def work(job):
            code, out = run_tool(job, argv, pct_parser)
            low = out.lower()
            if code != 0:
                if any(k in low for k in ("no stlink", "no st-link", "unable to open", "not detected", "no debug probe",
                                          "open failed", "couldn't find")):
                    raise RuntimeError(_T("Програматор ST-Link не знайдено. Перевірте USB-кабель і права "
                                       "(Linux: udev-правила stlink / група plugdev)."))
                if "target voltage" in low and "0.0" in low or "no target" in low or "cannot connect" in low \
                        or "failed to enter swd" in low:
                    raise RuntimeError(_T("Немає зв'язку з чипом: перевірте SWDIO/SWCLK/GND/3.3V або увімкніть "
                                       "«Connect under reset»."))
                raise RuntimeError(_TF('Утиліта завершилась з кодом {0}', code))
            return out

        def ok(out):
            info = parse_swd_info(out)
            if info:
                self._show_info(info)
            if action == "flash":
                self.chip_state.set(_T("Прошито"), "ok")
                self.notify.emit(_T("STM32 прошито"), _T("через ST-Link"), "online")
        self._start(title, work, on_ok=ok)

    def swd_probe(self):
        self._swd_run("probe", _T("Пошук ST-Link / чипа"))

    def swd_flash(self):
        self._swd_run("flash", _T("Прошивка через ST-Link"), need_file=True)

    def swd_erase(self):
        if QMessageBox.question(self, _T("Стерти"), _T("Стерти всю flash через ST-Link?")) == QMessageBox.StandardButton.Yes:
            self._swd_run("erase", _T("Стирання через ST-Link"))

    def swd_reset(self):
        self._swd_run("reset", _T("Reset через ST-Link"))

    # =============================== DFU ===============================
    def dfu_list(self):
        exe = self.tools.get("dfuutil")

        def work(job):
            code, out = run_tool(job, [exe, "-l"])
            devs = re.findall(r'Found DFU: \[([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\].*?alt=(\d+), name="([^"]*)"', out)
            if not devs:
                job.log(_T("DFU-пристроїв не знайдено. BOOT0=1 + RESET і підключіть USB чипа (не ST-Link)."), "warn")
            for vp, alt, name in devs:
                job.log(f"• {vp}  alt={alt}  {name}", "ok")
            return devs
        self._start(_T("Пошук DFU"), work)

    def dfu_flash(self):
        segs = self._need_file()
        if not segs:
            return
        exe = self.tools.get("dfuutil")
        start = segs[0][0]
        end = max(a + len(d) for a, d in segs)
        if end - start > 16 * 1024 * 1024:
            QMessageBox.warning(self, "DFU", _T("Сегменти .hex розкидані надто далеко — DFU пише суцільний образ."))
            return
        blob = bytearray(b"\xFF" * (end - start))
        for a, d in segs:
            blob[a - start:a - start + len(d)] = d
        tmp = tempfile.NamedTemporaryFile(prefix="stm32_dfu_", suffix=".bin", delete=False)
        tmp.write(bytes(blob))
        tmp.close()
        opts = f"0x{start:08X}" + (":mass-erase:force" if self.d_mass.isChecked() else "") + (":leave" if self.d_leave.isChecked() else "")
        leave = self.d_leave.isChecked()
        argv = [exe, "-a", self.d_alt.text().strip() or "0", "-d", "0483:df11", "-s", opts, "-D", tmp.name]

        def work(job):
            try:
                code, out = run_tool(job, argv, pct_parser)
            finally:
                try:
                    os.unlink(tmp.name)
                except OSError:
                    pass
            # 74 після «:leave» — нормально: чип пішов у програму, не відповівши на get_status
            if code != 0 and not (code == 74 and leave):
                raise RuntimeError(_TF('dfu-util завершився з кодом {0}', code))
            return out
        self._start(_T("Прошивка через USB DFU"), work,
                    on_ok=lambda _: (self.chip_state.set(_T("Прошито (DFU)"), "ok"),
                                     self.notify.emit(_T("STM32 прошито"), _T("через USB DFU"), "online")))

    def busy(self):
        return self.job is not None

    def shutdown(self):
        if self.job:
            self.job.cancel()
            self.job.wait(3000)


def parse_swd_info(out):
    """Витягнути назву чипа / обсяг flash з виводу st-info / CubeProgrammer / OpenOCD."""
    info = {}
    m = re.search(r"chipid:\s*0x([0-9a-fA-F]+)", out) or re.search(r"Device ID\s*:\s*0x([0-9a-fA-F]+)", out) \
        or re.search(r"device id = 0x([0-9a-fA-F]+)", out)
    if m:
        pid = int(m.group(1), 16) & 0xFFF
        name = DEVICES.get(pid, (None,))[0]
        info.update(pid=pid, name=name or f"STM32 (PID 0x{pid:03X})", family=DEVICES.get(pid, (None, None, None))[2])
    m = re.search(r"Device name\s*:\s*(.+)", out) or re.search(r"\bdev-type:\s*(.+)", out)
    if m:
        info["name"] = m.group(1).strip()
        info.setdefault("pid", 0)
    m = re.search(r"flash:\s*(\d+)\s*\(", out) or re.search(r"Flash size\s*:\s*(\d+)\s*KBytes", out) \
        or re.search(r"flash size = (\d+) ?KiB", out, re.I)
    if m:
        v = int(m.group(1))
        info["flash_kb"] = v // 1024 if v > 8192 else v
    m = re.search(r"serial:\s*([0-9A-Fa-f]+)", out)
    if m:
        info["uid"] = m.group(1)
    return info if info.get("name") else None
