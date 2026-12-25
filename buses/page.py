"""Сторінка «Шини»: I2C (сканер, ідентифікація датчиків, регістри), SPI (обмін, JEDEC), SPI-flash (flashrom),
логічний аналізатор (sigrok-cli) з переглядачем сигналів і декодерами протоколів."""
from core.i18n import _T, _TF
import os
import re
import subprocess
import tempfile
import time

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                             QPlainTextEdit, QProgressBar, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
                             QSizePolicy, QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PrimaryPushButton, PushButton, SpinBox, ToolButton)

from core.app_settings import settings
from core.theme import qcolor
from core.ui import (Card, LogView, PageHeader, StatusBadge, field, human_size, is_dark, kind_color, mono_font, parse_int,
                     set_secondary)
from firmware.common import Cancelled, FirmwareJob, PortLease, PortPicker
from . import backends as b
from . import devices as dv
from . import tools as tl

CH_COLORS = ["#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#a78bfa", "#34d399", "#fb7185", "#60a5fa"]
# ті самі відтінки, темніші — для світлої теми (світлі лаймовий і жовтий на білому майже не видно)
CH_COLORS_LIGHT = ["#0284c7", "#db2777", "#4d7c0f", "#b45309", "#7c3aed", "#047857", "#e11d48", "#2563eb"]


class AdapterPicker(QWidget):
    """Вибір адаптера: Linux i2c-dev / spidev, FT232H, Bus Pirate (порт), CH341A."""

    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.combo = ComboBox()
        self.combo.setMinimumWidth(220)
        self.combo.currentIndexChanged.connect(self._changed)
        lay.addLayout(field(_T("Адаптер"), self.combo), 2)
        self.port = PortPicker()
        lay.addLayout(field(_T("Порт Bus Pirate"), self.port), 2)
        btn = ToolButton(FIF.SYNC)
        btn.setToolTip(_T("Оновити список адаптерів"))
        btn.clicked.connect(self.refresh)
        lay.addLayout(field(" ", btn))
        self.refresh()

    def refresh(self):
        cur = self.combo.currentData()
        self.combo.blockSignals(True)
        self.combo.clear()
        if self.kind == "i2c":
            for dev, name in b.linux_i2c_buses():
                self.combo.addItem(f"Linux {dev}" + (f" — {name}" if name else ""), userData=("linux", dev))
        else:
            for dev in b.linux_spi_devices():
                self.combo.addItem(f"Linux {dev}", userData=("linux", dev))
        for url, desc in b.ftdi_devices():
            self.combo.addItem(desc, userData=("ftdi", url))
        self.combo.addItem(_T("Bus Pirate (порт нижче)"), userData=("buspirate", None))
        self.combo.addItem("CH341A (1a86:5512)", userData=("ch341", None))
        self.combo.blockSignals(False)
        keys = [self.combo.itemData(i) for i in range(self.combo.count())]
        saved = cur or tuple(settings.get(f"bus_{self.kind}_adapter") or ()) or None
        if saved in keys:
            self.combo.setCurrentIndex(keys.index(saved))
        self._changed()

    def _changed(self, *_):
        d = self.combo.currentData()
        self.port.setEnabled(bool(d) and d[0] == "buspirate")
        if d:
            settings.put(**{f"bus_{self.kind}_adapter": list(d)})

    def make(self):
        kind, arg = self.combo.currentData()
        if kind == "buspirate":
            arg = self.port.port()
            if not arg:
                raise b.BusError(_T("Оберіть порт Bus Pirate"))
        if self.kind == "i2c":
            return {"linux": b.LinuxI2C, "ftdi": b.FtdiI2C, "buspirate": b.BusPirateI2C}.get(kind, None)(arg) \
                if kind != "ch341" else b.Ch341I2C()
        return {"linux": b.LinuxSPI, "ftdi": b.FtdiSPI, "buspirate": b.BusPirateSPI}.get(kind, None)(arg) \
            if kind != "ch341" else b.Ch341SPI()

    def serial_port(self):
        d = self.combo.currentData()
        return self.port.port() if d and d[0] == "buspirate" else None


class Waveform(QWidget):
    """Цифрові сигнали з VCD: колесо — масштаб, перетягування — зсув, анотації декодера знизу."""

    def __init__(self):
        super().__init__()
        self.data, self.scale, self.end = {}, 1e-9, 1
        self.view = (0, 1)
        self.ann = []                    # [(t0, t1, текст)]
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self._drag = None

    def set_data(self, scale, data, end):
        self.scale, self.data, self.end = scale, data, max(end, 1)
        self.view = (0, self.end)
        self.ann = []
        self.update()

    def set_annotations(self, ann):
        self.ann = ann
        self.update()

    def wheelEvent(self, e):
        a, z = self.view
        span = z - a
        x = (e.position().x() - 70) / max(1, self.width() - 80)
        center = a + span * max(0.0, min(1.0, x))
        k = 0.8 if e.angleDelta().y() > 0 else 1.25
        span = max(10, min(self.end, span * k))
        a = max(0, center - span * x)
        self.view = (a, min(self.end, a + span))
        self.update()

    def mousePressEvent(self, e):
        self._drag = (e.position().x(), self.view)

    def mouseMoveEvent(self, e):
        if self._drag:
            x0, (a, z) = self._drag
            dt = (x0 - e.position().x()) / max(1, self.width() - 80) * (z - a)
            na = max(0, min(self.end - (z - a), a + dt))
            self.view = (na, na + (z - a))
            self.update()

    def mouseReleaseEvent(self, _e):
        self._drag = None

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        fg = qcolor("text_secondary")
        grid = qcolor("divider")
        if not self.data:
            p.setPen(fg)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, _T("Немає даних — захопіть сигнал або відкрийте .vcd"))
            return
        left, right = 70, self.width() - 10
        lanes = list(self.data)
        ann_h = 26 if self.ann else 0
        lane_h = max(24, min(48, (self.height() - 30 - ann_h) // max(1, len(lanes))))
        a, z = self.view
        span = max(1, z - a)

        def xs(t):
            return left + (t - a) / span * (right - left)
        f = QFont(self.font())
        f.setPointSize(8)
        p.setFont(f)
        for k in range(11):          # сітка часу
            t = a + span * k / 10
            x = xs(t)
            p.setPen(grid)
            p.drawLine(int(x), 0, int(x), self.height() - 18)
            p.setPen(fg)
            p.drawText(QRectF(x - 40, self.height() - 16, 80, 14), Qt.AlignmentFlag.AlignCenter, _fmt_t(t * self.scale))
        for i, name in enumerate(lanes):
            y0 = 6 + i * lane_h
            hi, lo = y0 + 4, y0 + lane_h - 6
            p.setPen(fg)
            p.drawText(QRectF(4, y0, left - 8, lane_h), Qt.AlignmentFlag.AlignVCenter, name)
            colors = CH_COLORS if is_dark() else CH_COLORS_LIGHT
            pen = QPen(QColor(colors[i % len(colors)]))
            pen.setWidthF(1.5)
            p.setPen(pen)
            pts = self.data[name]
            last_v, last_x = None, left
            for t, v in pts:
                if t > z:
                    break
                x = max(left, xs(t))
                if last_v is not None and t >= a:
                    if v == last_v:
                        continue                  # той самий рівень — не фронт, лінія триває
                    yv = hi if last_v else lo
                    p.drawLine(QPointF(last_x, yv), QPointF(x, yv))
                    p.drawLine(QPointF(x, hi), QPointF(x, lo))
                last_v, last_x = v, x
            if last_v is not None:
                yv = hi if last_v else lo
                p.drawLine(QPointF(last_x, yv), QPointF(right, yv))
        if self.ann:
            y = 6 + len(lanes) * lane_h + 2
            for t0, t1, text in self.ann:
                if t1 < a or t0 > z:
                    continue
                r = QRectF(xs(t0), y, max(3, xs(t1) - xs(t0)), ann_h - 4)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(56, 189, 248, 60))
                p.drawRoundedRect(r, 3, 3)
                if r.width() > 18:
                    p.setPen(fg)
                    p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        p.end()


def _fmt_t(s):
    for unit, k in ((_T("с"), 1), (_T("мс"), 1e-3), (_T("мкс"), 1e-6), (_T("нс"), 1e-9)):
        if abs(s) >= k or unit == _T("нс"):
            return f"{s / k:.3g} {unit}"
    return f"{s:g}"


class BusesPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.job = None
        self._lease = None
        self.action_buttons = []
        self.log = LogView()
        self.log.setMinimumHeight(110)
        self.log.setPlaceholderText(_T("Тут з'явиться хід операцій з адаптером: сканування, читання, запис…"))
        # бажана висота логу не роздуває сторінку (інакше на 1366×768 з'являється прокрутка) — лише мінімум
        self.log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        lay.addWidget(PageHeader("🧵", _T("Шини й адаптери"),
                                 _T("I2C і SPI через FT232H, Bus Pirate, CH341A або Linux i2c-dev/spidev; програматор "
                                 "SPI-flash (flashrom); логічний аналізатор (sigrok) з декодерами протоколів")))
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_i2c(), "I2C")
        self.tabs.addTab(self._build_spi(), "SPI")
        self.tabs.addTab(self._build_flash(), "SPI-flash (flashrom)")
        self.tabs.addTab(self._build_la(), _T("Логічний аналізатор"))
        lay.addWidget(self.tabs, 3)
        r = QHBoxLayout()
        r.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        r.addWidget(self.progress, 1)
        self.job_state = StatusBadge(_T("Очікування"), "neutral")
        r.addWidget(self.job_state)
        self.btn_cancel = PushButton(FIF.CLOSE, _T("Скасувати"))
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(lambda: self.job and self.job.cancel())
        r.addWidget(self.btn_cancel)
        lay.addLayout(r)
        lay.addWidget(self.log, 1)

    # ------------------------------ спільне ------------------------------
    def _act(self, icon, text, fn, primary=False):
        btn = PrimaryPushButton(icon, text) if primary else PushButton(icon, text)
        btn.clicked.connect(fn)
        self.action_buttons.append(btn)
        return btn

    def busy(self):
        return self.job is not None

    def _run(self, title, fn, on_ok=None, port=None, quiet=False):
        if self.job:
            return
        if port:
            self._lease = PortLease(port).__enter__()
        self.job = FirmwareJob(fn, title)
        self.job.line.connect(self.log.log)
        self.job.progress_changed.connect(self._progress)
        self.job.finished_ok.connect(lambda res: self._done(True, res, on_ok, quiet))
        self.job.failed.connect(lambda msg: self._done(False, msg, None, quiet))
        for x in self.action_buttons:
            x.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.progress.setValue(0)
        if not quiet:
            self.job_state.set(title + "…", "accent")
            self.log.log(f"▶ {title}", "sys")
        self._t0 = time.time()
        self.job.start()

    def _progress(self, pct, label):
        self.progress.setRange(0, 0 if pct < 0 else 100)
        if pct >= 0:
            self.progress.setValue(pct)
        self.progress.setFormat(f"%p%  {label}" if label else "%p%")

    def _done(self, ok, res, on_ok, quiet):
        if self.job:
            self.job.wait(2000)
        self.job = None
        for x in self.action_buttons:
            x.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.progress.setRange(0, 100)
        if ok:
            self.progress.setValue(100)
            self.progress.setFormat(_T("готово"))
            if not quiet:
                self.job_state.set(_T("Готово"), "success")
                self.log.log(_TF('✔ Готово за {0:.1f} с', time.time() - self._t0), "ok")
            if on_ok:
                on_ok(res)
        else:
            self.progress.setFormat(_T("помилка"))
            self.job_state.set(_T("Помилка"), "danger")
            self.log.log(f"✖ {res}", "err")
        if self._lease:
            lease, self._lease = self._lease, None
            lease.__exit__(None, None, None)

    def _with_bus(self, picker, fn, opener):
        """Відкрити шину, виконати fn(bus), закрити."""
        def work(job):
            try:
                bus = picker.make()
                opener(bus)
            except b.BusError as e:
                raise RuntimeError(str(e)) from None
            except Exception as e:
                raise RuntimeError(f"{type(e).__name__}: {e}") from None
            try:
                return fn(job, bus)
            except b.BusError as e:
                raise RuntimeError(str(e)) from None
            finally:
                try:
                    bus.close()
                except Exception:
                    pass
        return work

    @staticmethod
    def _proc(job, cmd, parse_progress=None):
        job.log(" ".join(cmd), "dim")
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        out, buf = [], ""
        while True:
            ch = p.stdout.read(1)
            if not ch:
                break
            if ch in "\r\n":
                line, buf = buf, ""
                if line.strip():
                    out.append(line)
                    pr = parse_progress(line) if parse_progress else None
                    if pr:
                        job.progress(pr[1], pr[0])
                    else:
                        job.log(line, "rx")
                if job.cancelled:
                    p.terminate()
                    raise Cancelled()
            else:
                buf += ch
        p.wait()
        return p.returncode, "\n".join(out)

    # ============================== I2C ==============================
    def _build_i2c(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.i2c_ad = AdapterPicker("i2c")
        r.addWidget(self.i2c_ad, 4)
        self.i2c_speed = ComboBox()
        for t, v in ((_T("100 кГц"), 100_000), (_T("400 кГц"), 400_000), (_T("50 кГц"), 50_000), (_T("10 кГц"), 10_000)):
            self.i2c_speed.addItem(t, userData=v)
        r.addLayout(field(_T("Швидкість"), self.i2c_speed))
        r.addLayout(field(" ", self._act(FIF.SEARCH, _T("Сканувати шину"), self.i2c_scan, True)))
        lay.addLayout(r)
        split = QSplitter(Qt.Orientation.Horizontal)
        c = Card(_T("Карта адрес (як i2cdetect)"))
        self.i2c_grid = QTableWidget(8, 16)
        self.i2c_grid.setHorizontalHeaderLabels([f"{i:X}" for i in range(16)])
        self.i2c_grid.setVerticalHeaderLabels([f"{i:X}0" for i in range(8)])
        self.i2c_grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.i2c_grid.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.i2c_grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.i2c_grid.setFont(mono_font(9))
        self.i2c_grid.horizontalHeader().setMinimumSectionSize(24)
        self.i2c_grid.verticalHeader().setMinimumSectionSize(22)
        self.i2c_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.i2c_grid.setMinimumSize(16 * 26 + 44, 250)
        self.i2c_grid.cellClicked.connect(self._grid_clicked)
        self._clear_grid()
        c.body.addWidget(self.i2c_grid)
        self.i2c_found = QLabel("")
        self.i2c_found.setWordWrap(True)
        self.i2c_found.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c.body.addWidget(self.i2c_found)
        split.addWidget(c)
        c = Card(_T("Регістри"))
        r = QHBoxLayout()
        self.i2c_addr = LineEdit()
        self.i2c_addr.setPlaceholderText("0x76")
        self.i2c_addr.setFixedWidth(90)
        r.addLayout(field(_T("Адреса"), self.i2c_addr))
        self.i2c_reg = LineEdit()
        self.i2c_reg.setText("0x00")
        self.i2c_reg.setFixedWidth(90)
        r.addLayout(field(_T("Регістр"), self.i2c_reg))
        self.i2c_n = SpinBox()
        self.i2c_n.setRange(1, 256)
        self.i2c_n.setValue(1)
        r.addLayout(field(_T("Байтів"), self.i2c_n))
        self.i2c_r16 = CheckBox(_T("16-біт адреса регістра"))
        self.i2c_r16.setToolTip(_T("Для EEPROM 24C32 і більших"))
        r.addLayout(field(" ", self.i2c_r16))
        r.addStretch(1)
        c.body.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(self._act(FIF.VIEW, _T("Читати"), self.i2c_read, True))
        r.addWidget(self._act(FIF.LIBRARY, _T("Дамп 256 регістрів"), self.i2c_dump))
        self.i2c_data = LineEdit()
        self.i2c_data.setPlaceholderText(_T("дані HEX для запису, напр. 0F A0"))
        r.addWidget(self.i2c_data, 1)
        r.addWidget(self._act(FIF.EDIT, _T("Записати"), self.i2c_write))
        c.body.addLayout(r)
        self.i2c_out = QPlainTextEdit()
        self.i2c_out.setReadOnly(True)
        self.i2c_out.setFont(mono_font(10))
        c.body.addWidget(self.i2c_out, 1)
        split.addWidget(c)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)
        return w

    def _clear_grid(self):
        for r in range(8):
            for c in range(16):
                a = r * 16 + c
                it = QTableWidgetItem("" if 0x08 <= a <= 0x77 else "  ")
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it.setForeground(QColor(kind_color("dim") or "gray"))
                it.setText("--" if 0x08 <= a <= 0x77 else "")
                self.i2c_grid.setItem(r, c, it)

    def _grid_clicked(self, r, c):
        it = self.i2c_grid.item(r, c)
        if it and it.text() not in ("--", ""):
            self.i2c_addr.setText(f"0x{r * 16 + c:02X}")

    def _i2c_open(self):
        return lambda bus: bus.open(self.i2c_speed.currentData())

    def i2c_scan(self):
        def fn(job, bus):
            found = []
            for i, a in enumerate(range(0x08, 0x78)):
                job.check_cancel()
                if bus.probe(a):
                    found.append((a, dv.i2c_identify(bus, a)))
                if i % 8 == 0:
                    job.progress(int(i * 100 / 112), f"0x{a:02X}")
            return found
        self._run(_T("Сканування I2C"), self._with_bus(self.i2c_ad, fn, self._i2c_open()), self._scan_done,
                  self.i2c_ad.serial_port())

    def _scan_done(self, found):
        self._clear_grid()
        lines = []
        for a, ident in found:
            it = self.i2c_grid.item(a // 16, a % 16)
            it.setText(f"{a:02X}")
            it.setForeground(QColor(kind_color("ok")))
            f = it.font()
            f.setBold(True)
            it.setFont(f)
            guess = dv.i2c_guess(a)
            it.setToolTip(ident or guess or _T("невідомий пристрій"))
            lines.append(f"<b>0x{a:02X}</b> — " + (f"<span style='color:{kind_color('ok')}'>{ident}</span>"
                                                     if ident else (guess or _T("невідомий"))))
        self.i2c_found.setText("<br>".join(lines) if lines else
                               _T("Нічого не відповіло. Перевірте SDA/SCL, підтяжки 4.7 кОм і живлення датчика."))
        if found:
            self.i2c_addr.setText(f"0x{found[0][0]:02X}")
        self.log.log(_TF('I2C: знайдено {0} пристр.', len(found)), "ok" if found else "warn")

    def _i2c_target(self):
        a = parse_int(self.i2c_addr.text())
        if a is None or not 0 <= a < 0x80:
            raise RuntimeError(_T("Вкажіть 7-бітну адресу, напр. 0x76"))
        return a

    def i2c_read(self):
        try:
            a = self._i2c_target()
        except RuntimeError as e:
            self.log.log(str(e), "err")
            return
        reg, n, r16 = parse_int(self.i2c_reg.text(), 0), self.i2c_n.value(), self.i2c_r16.isChecked()

        def fn(job, bus):
            return reg, bus.read_reg(a, reg, n, r16)
        self._run(_TF('I2C 0x{0:02X}: читання', a), self._with_bus(self.i2c_ad, fn, self._i2c_open()), self._show_regs,
                  self.i2c_ad.serial_port(), quiet=True)

    def i2c_dump(self):
        try:
            a = self._i2c_target()
        except RuntimeError as e:
            self.log.log(str(e), "err")
            return

        def fn(job, bus):
            data = bytearray()
            for base in range(0, 256, 16):
                job.check_cancel()
                data += bus.read_reg(a, base, 16)
                job.progress(base * 100 // 256, "")
            return 0, bytes(data)
        self._run(_TF('I2C 0x{0:02X}: дамп', a), self._with_bus(self.i2c_ad, fn, self._i2c_open()), self._show_regs,
                  self.i2c_ad.serial_port())

    def _show_regs(self, res):
        reg, data = res
        lines = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            lines.append(f"{reg + i:02X}: " + " ".join(f"{x:02X}" for x in chunk).ljust(48) + " "
                         + "".join(chr(x) if 32 <= x < 127 else "·" for x in chunk))
        if len(data) == 1:
            v = data[0]
            lines.append(f"\n= {v} (dec)  0b{v:08b}")
        self.i2c_out.setPlainText("\n".join(lines))

    def i2c_write(self):
        try:
            a = self._i2c_target()
            data = bytes.fromhex(self.i2c_data.text().replace(" ", ""))
        except (RuntimeError, ValueError) as e:
            self.log.log(str(e) or _T("Некоректний HEX"), "err")
            return
        reg, r16 = parse_int(self.i2c_reg.text(), 0), self.i2c_r16.isChecked()

        def fn(job, bus):
            bus.write_reg(a, reg, data, r16)
            job.log(f"0x{a:02X}[0x{reg:02X}] ← {data.hex(' ')}", "ok")
        self._run(_TF('I2C 0x{0:02X}: запис', a), self._with_bus(self.i2c_ad, fn, self._i2c_open()), None,
                  self.i2c_ad.serial_port())

    # ============================== SPI ==============================
    def _build_spi(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.spi_ad = AdapterPicker("spi")
        r.addWidget(self.spi_ad, 4)
        self.spi_speed = ComboBox()
        for t, v in ((_T("1 МГц"), 1_000_000), (_T("4 МГц"), 4_000_000), (_T("8 МГц"), 8_000_000), (_T("250 кГц"), 250_000)):
            self.spi_speed.addItem(t, userData=v)
        r.addLayout(field(_T("Частота"), self.spi_speed))
        self.spi_mode = ComboBox()
        self.spi_mode.addItems(["Mode 0", "Mode 1", "Mode 2", "Mode 3"])
        r.addLayout(field(_T("Режим"), self.spi_mode))
        lay.addLayout(r)
        c = Card(_T("Обмін"))
        r = QHBoxLayout()
        self.spi_tx = LineEdit()
        self.spi_tx.setPlaceholderText(_T("байти HEX, що надсилаються (CS↓ … CS↑), напр. 9F"))
        r.addWidget(self.spi_tx, 1)
        self.spi_rx = SpinBox()
        self.spi_rx.setRange(0, 4096)
        self.spi_rx.setValue(4)
        r.addLayout(field(_T("Прочитати байтів"), self.spi_rx))
        r.addLayout(field(" ", self._act(FIF.PLAY, _T("Надіслати"), self.spi_xfer, True)))
        r.addLayout(field(" ", self._act(FIF.TAG, _T("JEDEC ID флешки"), self.spi_jedec)))
        c.body.addLayout(r)
        self.spi_out = QPlainTextEdit()
        self.spi_out.setReadOnly(True)
        self.spi_out.setFont(mono_font(10))
        c.body.addWidget(self.spi_out, 1)
        lay.addWidget(c, 1)
        return w

    def _spi_open(self):
        return lambda bus: bus.open(self.spi_speed.currentData(), self.spi_mode.currentIndex())

    def spi_xfer(self):
        try:
            tx = bytes.fromhex(self.spi_tx.text().replace(" ", ""))
        except ValueError:
            self.log.log(_T("Некоректний HEX"), "err")
            return
        n = self.spi_rx.value()

        def fn(job, bus):
            return tx, bus.transfer(tx, n)
        self._run(_T("SPI обмін"), self._with_bus(self.spi_ad, fn, self._spi_open()), self._spi_show,
                  self.spi_ad.serial_port(), quiet=True)

    def _spi_show(self, res):
        tx, rx = res
        self.spi_out.appendPlainText(f"→ {tx.hex(' ') or '—'}\n← {rx.hex(' ') or '—'}\n")

    def spi_jedec(self):
        def fn(job, bus):
            return bus.transfer(b"\x9F", 3)
        self._run("SPI: JEDEC ID", self._with_bus(self.spi_ad, fn, self._spi_open()),
                  lambda rx: self.spi_out.appendPlainText(f"JEDEC ID: {rx.hex(' ')} → {dv.jedec_decode(rx)}\n"),
                  self.spi_ad.serial_port())

    # ============================== flashrom ==============================
    def _build_flash(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        c = Card(_T("Програматор SPI-flash"), _T("Прочитати/записати мікросхему 25Qxx: BIOS, роутери, ESP-модулі, "
                                             "дампи прошивок. Прищіпка SOIC8 або колодка"))
        r = QHBoxLayout()
        self.fr_prog = ComboBox()
        for k, v in tl.FLASHROM_PROGRAMMERS:
            self.fr_prog.addItem(v, userData=k)
        r.addLayout(field(_T("Програматор"), self.fr_prog), 2)
        self.fr_port = PortPicker()
        r.addLayout(field(_T("Порт (Bus Pirate / serprog)"), self.fr_port), 2)
        self.fr_chip = EditableComboBox()
        self.fr_chip.setPlaceholderText(_T("авто"))
        r.addLayout(field(_T("Чип (якщо кілька збігів)"), self.fr_chip))
        self.fr_state = StatusBadge("", "neutral")
        r.addLayout(field(" ", self.fr_state))
        c.body.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(self._act(FIF.SEARCH, _T("Визначити чип"), lambda: self.fr("probe"), True))
        r.addWidget(self._act(FIF.DOWNLOAD, _T("Прочитати → файл"), lambda: self.fr("read")))
        r.addWidget(self._act(FIF.SEND, _T("Записати файл"), lambda: self.fr("write")))
        r.addWidget(self._act(FIF.COMPLETED, _T("Звірити з файлом"), lambda: self.fr("verify")))
        r.addWidget(self._act(FIF.ERASE_TOOL, _T("Стерти"), lambda: self.fr("erase")))
        r.addStretch(1)
        c.body.addLayout(r)
        self.fr_info = CaptionLabel(_T("Порада: прочитайте чип двічі й порівняйте файли (кнопка «Звірити») — так видно "
                              "поганий контакт прищіпки до того, як щось записувати."))
        self.fr_info.setWordWrap(True)
        set_secondary(self.fr_info)
        c.body.addWidget(self.fr_info)
        lay.addWidget(c)
        lay.addStretch(1)
        p = tl.flashrom()
        self.fr_state.set("flashrom" if p else "sudo apt install flashrom", "ok" if p else "warn")
        return w

    def fr(self, action):
        exe = tl.flashrom()
        if not exe:
            self.log.log(_T("flashrom не встановлено: sudo apt install flashrom"), "err")
            return
        path = ""
        if action == "read":
            path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти дамп"), f"flash_{time.strftime('%Y%m%d_%H%M')}.bin",
                                                  _T("Бінарник (*.bin)"))
        elif action in ("write", "verify"):
            path, _ = QFileDialog.getOpenFileName(self, _T("Файл образу"), "", _T("Бінарник (*.bin *.rom);;Усі (*)"))
        if action in ("read", "write", "verify") and not path:
            return
        if action in ("write", "erase") and QMessageBox.question(
                self, _T("Підтвердження"), _T("Дані на мікросхемі буде ") + (_T("перезаписано") if action == "write" else _T("стерто"))
                + _T(". Ви зробили резервну копію (Прочитати → файл)?")) != QMessageBox.StandardButton.Yes:
            return
        prog = self.fr_prog.currentData()
        port = self.fr_port.port() if "{port}" in prog else ""
        args = tl.flashrom_args(prog, port, self.fr_chip.text().strip(), action, path)

        def work(job):
            code, out = self._proc(job, [exe] + args, tl.flashrom_progress)
            found = tl.flashrom_found(out)
            if code:
                raise RuntimeError(tl.flashrom_explain(out) or _TF('flashrom: код {0}', code))
            return found
        self._run(f"flashrom: {action}", work, self._fr_done, port or None)

    def _fr_done(self, found):
        if found:
            name, kb = found[0]
            self.fr_state.set(_TF('{0} · {1} КБ', name, kb), "ok")
            if self.fr_chip.findText(name) < 0:
                self.fr_chip.addItem(name)

    # ============================== логічний аналізатор ==============================
    def _build_la(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.la_dev = ComboBox()
        self.la_dev.setMinimumWidth(180)
        r.addLayout(field(_T("Пристрій (sigrok)"), self.la_dev), 2)
        r.addLayout(field(" ", self._act(FIF.SEARCH, _T("Знайти"), self.la_scan)))
        self.la_rate = ComboBox()
        for t, v in ((_T("1 МГц"), "1M"), (_T("4 МГц"), "4M"), (_T("12 МГц"), "12M"), (_T("24 МГц"), "24M"), (_T("200 кГц"), "200k")):
            self.la_rate.addItem(t, userData=v)
        r.addLayout(field(_T("Частота"), self.la_rate))
        self.la_samples = ComboBox()
        for v in ("100k", "1M", "10M"):
            self.la_samples.addItem(v, userData=v)
        self.la_samples.setCurrentIndex(1)
        r.addLayout(field(_T("Вибірок"), self.la_samples))
        self.la_ch = LineEdit()
        self.la_ch.setText("D0,D1,D2,D3")
        self.la_ch.setFixedWidth(140)
        r.addLayout(field(_T("Канали"), self.la_ch))
        r.addLayout(field(" ", self._act(FIF.PLAY_SOLID, _T("Захопити"), self.la_capture, True)))
        r.addLayout(field(" ", self._act(FIF.FOLDER, _T("Відкрити .vcd"), self.la_open)))
        self.la_state = StatusBadge("", "neutral")
        r.addLayout(field(" ", self.la_state))
        lay.addLayout(r)
        r = QHBoxLayout()
        self.la_dec = ComboBox()
        self.la_dec.addItem(_T("Без декодера"), userData=None)
        for k, (name, _pd, _ann) in tl.DECODERS.items():
            self.la_dec.addItem(name, userData=k)
        r.addLayout(field(_T("Декодер"), self.la_dec))
        self.la_dch = LineEdit()
        self.la_dch.setText("D0")
        self.la_dch.setToolTip(_T("Канали для декодера через кому: UART rx; I2C scl,sda; SPI clk,mosi,miso,cs"))
        self.la_dch.setFixedWidth(160)
        r.addLayout(field(_T("Канали декодера"), self.la_dch))
        self.la_baud = LineEdit()
        self.la_baud.setText("115200")
        self.la_baud.setFixedWidth(100)
        r.addLayout(field(_T("Швидкість (UART/CAN)"), self.la_baud))
        r.addLayout(field(" ", self._act(FIF.SEARCH, _T("Декодувати"), self.la_decode)))
        r.addStretch(1)
        lay.addLayout(r)
        self.wave = Waveform()
        lay.addWidget(self.wave, 2)
        self.la_ann = QPlainTextEdit()
        self.la_ann.setReadOnly(True)
        self.la_ann.setFont(mono_font(10))
        self.la_ann.setMaximumHeight(130)
        self.la_ann.setPlaceholderText(_T("Результат декодера з'явиться тут"))
        lay.addWidget(self.la_ann)
        self.vcd_path = None
        p = tl.sigrok()
        self.la_state.set("sigrok-cli" if p else "sudo apt install sigrok-cli", "ok" if p else "warn")
        return w

    def la_scan(self):
        exe = tl.sigrok()
        if not exe:
            self.log.log(_T("sigrok-cli не встановлено: sudo apt install sigrok-cli (для FX2-аналізаторів також "
                         "sigrok-firmware-fx2lafw)"), "err")
            return

        def work(job):
            code, out = self._proc(job, [exe, "--scan"])
            return tl.sigrok_scan_parse(out)

        def done(devs):
            self.la_dev.clear()
            for drv, desc, chans in devs:
                self.la_dev.addItem(_TF('{0} ({1}, {2} кан.)', desc, drv, len(chans)), userData=drv)
            if not devs:
                self.la_dev.addItem(_T("— не знайдено —"), userData=None)
        self._run(_T("sigrok: пошук пристроїв"), work, done)

    def la_capture(self):
        exe, drv = tl.sigrok(), self.la_dev.currentData()
        if not exe or not drv:
            self.log.log(_T("Спершу «Знайти» пристрій sigrok"), "err")
            return
        out = os.path.join(tempfile.gettempdir(), f"edt-capture-{int(time.time())}.vcd")
        chans = [c.strip() for c in self.la_ch.text().split(",") if c.strip()]
        args = tl.sigrok_args(drv, self.la_rate.currentData(), self.la_samples.currentData(), chans, out)

        def work(job):
            job.progress(-1, _T("захоплення…"))
            code, txt = self._proc(job, [exe] + args)
            if code or not os.path.isfile(out):
                raise RuntimeError(_TF('sigrok-cli: код {0}', code))
            return out
        self._run(_T("Захоплення"), work, self._load_vcd)

    def la_open(self):
        p, _ = QFileDialog.getOpenFileName(self, "VCD", "", _T("VCD (*.vcd);;Усі (*)"))
        if p:
            self._load_vcd(p)

    def _load_vcd(self, path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                scale, data, end = tl.parse_vcd(f.read())
        except OSError as e:
            self.log.log(str(e), "err")
            return
        self.vcd_path = path
        self.wave.set_data(scale, data, end)
        n = sum(len(v) for v in data.values())
        self.log.log(_TF('VCD: {0} канал(ів), {1} фронтів, тривалість {2}', len(data), n, _fmt_t(end * scale)), "ok")

    def la_decode(self):
        exe, dec = tl.sigrok(), self.la_dec.currentData()
        if not dec:
            self.wave.set_annotations([])
            return
        if not exe or not self.vcd_path:
            self.log.log(_T("Потрібні sigrok-cli і захоплений/відкритий VCD"), "err")
            return
        chs = [c.strip() for c in self.la_dch.text().split(",")] + ["D1", "D2", "D3"]
        params = {"ch": chs[0], "ch2": chs[1], "ch3": chs[2], "ch4": chs[3], "baud": self.la_baud.text().strip()}
        args = tl.sigrok_decode_args(self.vcd_path, dec, params)

        def work(job):
            code, out = self._proc(job, [exe] + args + ["--protocol-decoder-samplenum"])
            if code:
                raise RuntimeError(_TF('sigrok-cli: код {0}', code))
            return out

        def done(out):
            self.la_ann.setPlainText(out)
            ann = []
            for ln in out.splitlines():
                m = re.match(r"^(\d+)-(\d+)\s+\S+:\s*(?:\S+:\s*)?\"?([^\"]*)\"?", ln)
                if m:
                    ann.append((int(m.group(1)), int(m.group(2)), m.group(3)[:12]))
            # номери вибірок → час VCD: VCD від sigrok має timescale = 1/samplerate, тож збігаються
            self.wave.set_annotations(ann)
        self._run(_T("Декодування"), work, done)

    def shutdown(self):
        if self.job:
            self.job.cancel()
            self.job.wait(3000)
