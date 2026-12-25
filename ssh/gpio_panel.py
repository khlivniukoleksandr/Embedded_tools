"""Вкладка GPIO: стан пінів Raspberry Pi (режим, підтяжка, рівень) у вигляді 40-піновго роз'єму та таблиці,
автооновлення, підсвітка змін і журнал змін, виявлення I²C/SPI/UART/1-Wire.

Лише ЧИТАННЯ: ніяких команд, що змінюють стан пінів, не виконується."""
from core.i18n import _T, _TF
import re
import shlex
import time

from PyQt6.QtCore import Qt, QTimer, QRectF, QPointF, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QGuiApplication
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem, QAbstractItemView, QListWidget,
    QSplitter, QToolTip
)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, PrimaryPushButton, SearchLineEdit,
                            StrongBodyLabel, TransparentToolButton)
from qfluentwidgets import FluentIcon as FIF

from core.theme import FONT_PX, SPACE
from core.ui import KIND_COLORS_DARK, KIND_COLORS_LIGHT, SectionTitle, kind_color, set_font_px, set_secondary
from .menu_icons import icon_button, plain

from .service_manager import CmdThread

# фізичний пін -> (ім'я, GPIO BCM або None, тип)
HEADER = {
    1: ("3V3", None, "3v3"), 2: ("5V", None, "5v"), 3: ("GPIO2 · SDA1", 2, "gpio"), 4: ("5V", None, "5v"),
    5: ("GPIO3 · SCL1", 3, "gpio"), 6: ("GND", None, "gnd"), 7: ("GPIO4 · GPCLK0", 4, "gpio"),
    8: ("GPIO14 · TXD0", 14, "gpio"), 9: ("GND", None, "gnd"), 10: ("GPIO15 · RXD0", 15, "gpio"),
    11: ("GPIO17", 17, "gpio"), 12: ("GPIO18 · PWM0", 18, "gpio"), 13: ("GPIO27", 27, "gpio"), 14: ("GND", None, "gnd"),
    15: ("GPIO22", 22, "gpio"), 16: ("GPIO23", 23, "gpio"), 17: ("3V3", None, "3v3"), 18: ("GPIO24", 24, "gpio"),
    19: ("GPIO10 · MOSI", 10, "gpio"), 20: ("GND", None, "gnd"), 21: ("GPIO9 · MISO", 9, "gpio"),
    22: ("GPIO25", 25, "gpio"), 23: ("GPIO11 · SCLK", 11, "gpio"), 24: ("GPIO8 · CE0", 8, "gpio"),
    25: ("GND", None, "gnd"), 26: ("GPIO7 · CE1", 7, "gpio"), 27: ("GPIO0 · ID_SD", 0, "gpio"),
    28: ("GPIO1 · ID_SC", 1, "gpio"), 29: ("GPIO5", 5, "gpio"), 30: ("GND", None, "gnd"), 31: ("GPIO6", 6, "gpio"),
    32: ("GPIO12 · PWM0", 12, "gpio"), 33: ("GPIO13 · PWM1", 13, "gpio"), 34: ("GND", None, "gnd"),
    35: ("GPIO19 · PCM_FS", 19, "gpio"), 36: ("GPIO16", 16, "gpio"), 37: ("GPIO26", 26, "gpio"),
    38: ("GPIO20 · PCM_DIN", 20, "gpio"), 39: ("GND", None, "gnd"), 40: ("GPIO21 · PCM_DOUT", 21, "gpio"),
}
BCM_TO_PIN = {v[1]: p for p, v in HEADER.items() if v[1] is not None}

READ_CMD = (
    "( pinctrl get 2>&1 || raspi-gpio get 2>&1 ); "
    "echo '###MODEL###'; tr -d '\\000' < /proc/device-tree/model 2>/dev/null; echo; "
    "echo '###IFACES###'; ls /dev/i2c-* /dev/spidev* /dev/serial0 /dev/ttyAMA0 /dev/ttyS0 2>/dev/null; "
    "ls /sys/bus/w1/devices 2>/dev/null | sed 's#^#w1:#'; "
    "echo '###TOOLS###'; command -v pinctrl raspi-gpio gpioinfo 2>/dev/null; true"
)

_PINCTRL = re.compile(r"^\s*(\d+):\s+(.*?)\s*\|\s*(hi|lo|--|-)?\s*(?://\s*(.*))?$")
HEADER_BCM = set(range(28))   # GPIO0..27 виведені на 40-піновий роз'єм (Pi 1B+ … Pi 5)


def is_header_pin(bcm, name=""):
    """Пін 40-пінового роз'єму? Внутрішні (Pi 4: 28–57, Pi 5: RP1 28–53 і BCM2712 100+/200+) — ні.
    Якщо pinctrl дав назву, вона має містити GPIO<n> (інакше це пін іншого контролера з тим самим номером)."""
    if bcm not in HEADER_BCM:
        return False
    if name and not re.search(rf"(?<![A-Z_])GPIO{bcm}\b", name):
        return False
    return True
_RASPI = re.compile(r"^GPIO\s+(\d+):\s*(.*)$")


def parse_pinctrl(text):
    """Формат `pinctrl get`:  ' 17: op dh pd | hi // GPIO17 = output' / ' 2: a0    pu | hi // GPIO2 = SDA1'."""
    out = {}
    for line in text.splitlines():
        m = _PINCTRL.match(line)
        if not m:
            continue
        bcm = int(m.group(1))
        tokens = m.group(2).split()
        func_tok = tokens[0] if tokens else ""
        pull = next((t for t in tokens if t in ("pu", "pd", "pn")), None)
        comment = (m.group(4) or "").strip()
        func = comment.split("=", 1)[1].strip() if "=" in comment else ""
        name = comment.split("=", 1)[0].strip() if comment else ""
        if func_tok == "ip":
            mode = "in"
        elif func_tok == "op":
            mode = "out"
        elif func_tok == "no":
            mode = "none"
        elif re.fullmatch(r"a\d", func_tok):
            mode = "alt"
        else:
            mode = func_tok or "?"
        lvl = {"hi": 1, "lo": 0}.get(m.group(3) or "")
        info = {"mode": mode, "pull": pull, "level": lvl, "func": func or func_tok, "raw": func_tok,
                "name": name, "header": is_header_pin(bcm, name)}
        # той самий номер з іншого контролера не повинен перезаписати пін роз'єму
        if bcm in out and out[bcm]["header"] and not info["header"]:
            continue
        out[bcm] = info
    return out


def parse_raspi_gpio(text):
    """Формат `raspi-gpio get`: 'GPIO 4: level=0 fsel=0 func=INPUT pull=DOWN' (+ 'alt=0')."""
    out = {}
    for line in text.splitlines():
        m = _RASPI.match(line.strip())
        if not m:
            continue
        bcm = int(m.group(1))
        kv = dict(re.findall(r"(\w+)=(\S*)", m.group(2)))
        fsel = kv.get("fsel", "")
        func = kv.get("func", "")
        if fsel == "0" or func.upper() == "INPUT":
            mode = "in"
        elif fsel == "1" or func.upper() == "OUTPUT":
            mode = "out"
        else:
            mode = "alt"
        pull = {"UP": "pu", "DOWN": "pd", "NONE": "pn"}.get(kv.get("pull", "").upper())
        lvl = kv.get("level")
        out[bcm] = {"mode": mode, "pull": pull, "level": int(lvl) if lvl in ("0", "1") else None,
                    "func": func.lower() if func else mode, "raw": fsel, "name": "", "header": is_header_pin(bcm)}
    return out


def parse_output(text):
    """-> (state dict, model, interfaces list, tools list, raw_gpio_text)"""
    gpio_part, _, rest = text.partition("###MODEL###")
    model_part, _, rest2 = rest.partition("###IFACES###")
    iface_part, _, tools_part = rest2.partition("###TOOLS###")
    state = parse_pinctrl(gpio_part)
    if not state:
        state = parse_raspi_gpio(gpio_part)
    ifaces = [l.strip() for l in iface_part.splitlines() if l.strip()]
    tools = [l.strip().split("/")[-1] for l in tools_part.splitlines() if l.strip()]
    return state, model_part.strip(), ifaces, tools, gpio_part


def pin_colors(kind, info):
    """-> (заливка, обводка) для піна."""
    if kind == "3v3":
        return "#f59e0b", "#b45309"
    if kind == "5v":
        return "#ef4444", "#991b1b"
    if kind == "gnd":
        return "#374151", "#111827"
    if not info:
        return "#6b7280", "#374151"
    mode, lvl = info["mode"], info.get("level")
    if mode == "alt":
        return "#a855f7", "#6b21a8"
    if mode == "out":
        return ("#22c55e", "#166534") if lvl else ("#14532d", "#22c55e")
    if mode == "in":
        return ("#38bdf8", "#075985") if lvl else ("#1e3a5f", "#38bdf8")
    return "#6b7280", "#374151"


class GpioHeaderWidget(QWidget):
    pin_clicked = pyqtSignal(int)          # BCM

    def __init__(self):
        super().__init__()
        self.state = {}
        self.changed = {}                  # bcm -> час, до якого підсвічуємо
        self.selected = None
        # 380 px вистачає для підписів обабіч роз'єму (довші з режимом пінів можна відкрити сплітером);
        # більше — і SSH-сторінка не влазить у 1366 px без горизонтальної прокрутки
        self.setMinimumSize(380, 560)
        self.setMouseTracking(True)
        self._hit = []

    def set_state(self, state, changed):
        self.state, self.changed = state, changed
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        text = pal.color(pal.ColorRole.WindowText)
        row_h = min(26, (self.height() - 20) / 20)
        cx_left, cx_right = self.width() / 2 - 16, self.width() / 2 + 16
        r = row_h * 0.38
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, row_h * 0.33))
        nf = QFont(f)
        nf.setPointSizeF(max(6.0, f.pointSizeF() * 0.8))
        p.setFont(f)
        body = QRectF(cx_left - 18, 6, 68, row_h * 20 + 10)
        p.setPen(QPen(QColor(128, 128, 128, 120), 1))
        p.setBrush(QColor(128, 128, 128, 25))
        p.drawRoundedRect(body, 8, 8)
        self._hit = []
        now = time.time()
        for pin in range(1, 41):
            name, bcm, kind = HEADER[pin]
            row = (pin - 1) // 2
            left = pin % 2 == 1
            cx = cx_left if left else cx_right
            cy = 14 + row * row_h + row_h / 2
            info = self.state.get(bcm) if bcm is not None else None
            fill, edge = pin_colors(kind, info)
            p.setBrush(QColor(fill))
            p.setPen(QPen(QColor(edge), 2))
            if pin == 1:
                p.drawRect(QRectF(cx - r, cy - r, 2 * r, 2 * r))
            else:
                p.drawEllipse(QPointF(cx, cy), r, r)
            if bcm is not None and self.changed.get(bcm, 0) > now:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor("#facc15"), 2))
                p.drawEllipse(QPointF(cx, cy), r + 4, r + 4)
            if bcm is not None and self.selected == bcm:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(text, 2, Qt.PenStyle.DotLine))
                p.drawEllipse(QPointF(cx, cy), r + 6, r + 6)
            label = name
            if info:
                func = info["func"] if info["mode"] == "alt" else info["mode"]
                lvl = "" if info.get("level") is None else (" ●1" if info["level"] else " ○0")
                label = f"{name}  [{func}]{lvl}"
            p.setFont(f)
            p.setPen(text)
            tw = p.fontMetrics().horizontalAdvance(label)
            if left:
                p.drawText(QPointF(cx - r - 10 - tw, cy + 4), label)
            else:
                p.drawText(QPointF(cx + r + 10, cy + 4), label)
            p.setFont(nf)
            p.setPen(QColor("#ffffff"))
            num = str(pin)
            p.drawText(QPointF(cx - p.fontMetrics().horizontalAdvance(num) / 2, cy + p.fontMetrics().ascent() / 2 - 1), num)
            self._hit.append((QRectF(cx - r - 3, cy - r - 3, 2 * r + 6, 2 * r + 6), pin, bcm))
        p.end()

    def mousePressEvent(self, e):
        pos = e.position()
        for rect, pin, bcm in self._hit:
            if rect.contains(pos) and bcm is not None:
                self.selected = bcm
                self.pin_clicked.emit(bcm)
                self.update()
                return

    def mouseMoveEvent(self, e):
        pos = e.position()
        for rect, pin, bcm in self._hit:
            if rect.contains(pos):
                name = HEADER[pin][0]
                info = self.state.get(bcm) if bcm is not None else None
                tip = _TF('Пін {0}: {1}', pin, name)
                if info:
                    tip += _TF('\nРежим: {0}  ({1})\nПідтяжка: {2}\nРівень: {3}', info['mode'], info['func'], info['pull'] or '—', info['level'])
                QToolTip.showText(e.globalPosition().toPoint(), tip, self)
                return


class GpioPanel(QWidget):
    INTERVALS = [(_T("Вручну"), 0), (_T("1 с"), 1000), (_T("2 с"), 2000), (_T("5 с"), 5000)]

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.state = {}
        self.prev = {}
        self.changed = {}
        self._thread = None
        self._use_sudo = False
        self._tools = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACE["sm"], 0, 0)
        root.setSpacing(SPACE["sm"])

        top = QHBoxLayout()
        top.setSpacing(SPACE["sm"])
        top.addWidget(set_font_px(StrongBodyLabel(plain(_T("🔌 Стан GPIO"))), FONT_PX["subtitle"]))
        self.model_lbl = set_secondary(BodyLabel(""))
        top.addWidget(self.model_lbl)
        top.addStretch()
        top.addWidget(set_secondary(BodyLabel(_T("Оновлення:"))))
        self.interval = ComboBox()
        self.interval.addItems([i[0] for i in self.INTERVALS])
        self.interval.setCurrentIndex(2)
        self.interval.currentIndexChanged.connect(self._apply_interval)
        top.addWidget(self.interval)
        self.btn_refresh = icon_button(_T("🔄 Прочитати"), PrimaryPushButton)
        self.btn_refresh.clicked.connect(lambda: self.refresh())
        top.addWidget(self.btn_refresh)
        self.chk_sudo = CheckBox(_T("через sudo"))
        self.chk_sudo.setToolTip(_T("Якщо без sudo з'являється «Permission denied» / «Unable to open /dev/gpiomem»"))
        self.chk_sudo.toggled.connect(lambda v: setattr(self, "_use_sudo", v))
        top.addWidget(self.chk_sudo)
        btn_copy = TransparentToolButton(FIF.COPY)
        btn_copy.setToolTip(_T("Копіювати стан таблицею"))
        btn_copy.clicked.connect(self.copy_state)
        top.addWidget(btn_copy)
        root.addLayout(top)

        self.status = CaptionLabel("")
        self.status.setWordWrap(True)
        self._status_kind("dim")
        root.addWidget(self.status)

        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split, 1)

        self.header = GpioHeaderWidget()
        self.header.pin_clicked.connect(self._select_bcm)
        split.addWidget(self.header)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(SPACE["sm"])
        flt = QHBoxLayout()
        flt.setSpacing(SPACE["sm"])
        self.filter = SearchLineEdit()
        self.filter.setPlaceholderText(plain(_T("🔎 Фільтр: GPIO17, alt, output, SDA…")))
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._fill_table)
        flt.addWidget(self.filter, 1)
        rl.addLayout(flt)
        # перемикачі — окремим рядком під фільтром, щоб права панель лишалась вузькою
        flt = QHBoxLayout()
        flt.setSpacing(SPACE["md"])
        self.chk_active = CheckBox(_T("лише використовувані"))
        self.chk_active.setToolTip(_T("Сховати піни у режимі input без підтяжки (типовий «вільний» стан)"))
        self.chk_active.toggled.connect(self._fill_table)
        flt.addWidget(self.chk_active)
        self.chk_internal = CheckBox(_T("внутрішні піни"))
        self.chk_internal.setToolTip(_T("Показати піни, яких немає на 40-піновому роз'ємі: Pi 4 — GPIO28–57 (SD, Wi-Fi/BT),\n"
                                     "Pi 5 — RP1 GPIO28–53 і контролери BCM2712 (номери 100+ / 200+). Зазвичай не потрібні."))
        self.chk_internal.toggled.connect(self._fill_table)
        flt.addWidget(self.chk_internal)
        flt.addStretch(1)
        rl.addLayout(flt)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["GPIO", _T("Пін"), _T("Режим"), _T("Функція"), _T("Підтяжка"), _T("Рівень"), _T("Назва")])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        for i, w in enumerate([62, 50, 60, 110, 72, 78]):
            self.table.setColumnWidth(i, w)
        self.table.itemSelectionChanged.connect(self._on_table_select)
        rl.addWidget(self.table, 3)

        self.iface_lbl = BodyLabel("")
        self.iface_lbl.setWordWrap(True)
        rl.addWidget(self.iface_lbl)
        rl.addWidget(SectionTitle(plain(_T("🕒 Зміни рівнів"))))
        self.log = QListWidget()
        self.log.setMaximumHeight(120)
        rl.addWidget(self.log, 1)
        split.addWidget(right)
        split.setSizes([420, 520])
        split.setStretchFactor(1, 1)

        legend = CaptionLabel(_T("● синій — input (темний = 0, світлий = 1)  ● зелений — output  ● фіолетовий — альтернативна функція "
                           "(I²C, SPI, UART…)  ● жовте кільце — рівень щойно змінився"))
        set_secondary(legend)
        legend.setWordWrap(True)
        root.addWidget(legend)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._anim = QTimer(self)
        self._anim.setInterval(400)
        self._anim.timeout.connect(self.header.update)
        self._apply_interval()

    def _status_kind(self, kind):
        """Колір рядка стану: dim — звичайний, warn — проблема (з палітри теми)."""
        if kind == "dim":
            set_secondary(self.status)
        else:
            # світла / темна тема — qfluentwidgets сам перемикає колір мітки
            self.status.setTextColor(QColor(KIND_COLORS_LIGHT[kind]), QColor(KIND_COLORS_DARK[kind]))

    @property
    def ssh(self):
        return self.host.ssh_client

    def _connected(self):
        return bool(self.ssh) and not getattr(self.host, "_connection_loss_handled", False)

    def _apply_interval(self, *_):
        ms = self.INTERVALS[self.interval.currentIndex()][1]
        if ms and self.isVisible():
            self._timer.start(ms)
            self._anim.start()
        else:
            self._timer.stop()
            self._anim.stop()

    def showEvent(self, e):
        super().showEvent(e)
        self._apply_interval()
        if self._connected():
            self.refresh()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._timer.stop()
        self._anim.stop()

    def on_disconnected(self):
        self._timer.stop()
        self.state, self.prev, self.changed = {}, {}, {}
        self.header.set_state({}, {})
        self.table.setRowCount(0)
        self.model_lbl.setText("")
        self.log.clear()

    def shutdown(self):
        self._timer.stop()
        self._anim.stop()
        if self._thread:
            try:
                self._thread.wait(1500)
            except Exception:
                pass

    def _tick(self):
        if self.isVisible() and self._connected():
            self.refresh(silent=True)

    def refresh(self, silent=False):
        if not self._connected():
            return
        if self._thread and self._thread.isRunning():
            return
        cmd = READ_CMD
        if self._use_sudo:
            pw = self.host._get_sudo_password()
            if pw is None:
                self.chk_sudo.setChecked(False)
                return
            cmd = cmd.replace("( pinctrl get 2>&1 || raspi-gpio get 2>&1 )",
                              f"( printf '%s\\n' {shlex.quote(pw)} | sudo -S -p '' pinctrl get 2>&1 || "
                              f"printf '%s\\n' {shlex.quote(pw)} | sudo -S -p '' raspi-gpio get 2>&1 )")
        t = CmdThread(self.ssh, cmd, tag="gpio", timeout=15)
        t.done.connect(self._on_read)
        t.problem.connect(lambda m: self.host.handle_connection_loss(m))
        self._thread = t
        if not silent:
            self.btn_refresh.setEnabled(False)
        t.start()

    def _on_read(self, code, out, tag):
        self.btn_refresh.setEnabled(True)
        try:
            state, model, ifaces, tools, raw = parse_output(out)
            self._tools = tools
            self.model_lbl.setText(model and f"— {model}")
            self._show_interfaces(ifaces)
            if not state:
                low = raw.lower()
                if "permission" in low or "unable to open" in low or "gpiomem" in low:
                    msg = (_T("⚠️ Немає прав читати GPIO. Увімкніть «через sudo» або додайте користувача в групу gpio: "
                           "sudo usermod -aG gpio $USER"))
                elif not tools:
                    msg = (_T("⚠️ Не знайдено `pinctrl` / `raspi-gpio`. Це не Raspberry Pi OS або інструмент не встановлено: "
                           "sudo apt install raspi-gpio"))
                else:
                    msg = _T("⚠️ Не вдалося розібрати вивід GPIO: ") + (raw.strip()[:200] or _T("порожньо"))
                self.status.setText(plain(msg))
                self._status_kind("warn")
                return
            self._update_state(state)
            n_head = sum(1 for i in state.values() if i.get("header", True))
            n_int = len(state) - n_head
            self.chk_internal.setText(_TF('внутрішні піни ({0})', n_int) if n_int else _T("внутрішні піни"))
            self.status.setText(_TF("Інструмент: {0} • оновлено {1} • роз'єм: {2} пінів", 'pinctrl' if 'pinctrl' in tools else 'raspi-gpio', time.strftime('%H:%M:%S'), n_head)
                                + (_TF(' • внутрішніх / інших контролерів: {0} (сховано)', n_int) if n_int and not
                                   self.chk_internal.isChecked() else _TF(' • внутрішніх: {0}', n_int) if n_int else ""))
            self._status_kind("dim")
        except Exception as e:
            self.status.setText(_TF('Помилка розбору: {0}', e))

    def _show_interfaces(self, ifaces):
        i2c = [i for i in ifaces if "/dev/i2c" in i]
        spi = [i for i in ifaces if "/dev/spidev" in i]
        uart = [i for i in ifaces if "serial0" in i or "ttyAMA" in i or "ttyS0" in i]
        w1 = [i for i in ifaces if i.startswith("w1:")]

        def dot(on):
            return f"<span style='color:{kind_color('ok' if on else 'dim')}'>●</span>"

        def mark(lst, label):
            return f"{dot(lst)} {label}" + (
                f" ({', '.join(x.split('/')[-1] for x in lst[:3])})" if lst else _T(" (вимкнено)"))
        self.iface_lbl.setText(_T("Інтерфейси: ") + "   ".join([
            mark(i2c, "I²C"), mark(spi, "SPI"), mark(uart, "UART"),
            f"{dot(w1)} 1-Wire" + (_TF(' ({0} пристр.)', len(w1)) if w1 else _T(" (немає)"))]))

    def _update_state(self, state):
        now = time.time()
        stamp = time.strftime("%H:%M:%S")
        if self.prev:
            for bcm, info in state.items():
                old = self.prev.get(bcm)
                if not info.get("header", True) and not self.chk_internal.isChecked():
                    continue
                if old and (old.get("level") != info.get("level") or old.get("mode") != info.get("mode")):
                    self.changed[bcm] = now + 3.0
                    if old.get("mode") != info.get("mode"):
                        txt = _TF('GPIO{0}: режим {1} → {2} ({3})', bcm, old.get('mode'), info.get('mode'), info.get('func'))
                    else:
                        txt = f"GPIO{bcm}: {old.get('level')} → {info.get('level')}  ({info.get('func')})"
                    self.log.insertItem(0, f"[{stamp}] {txt}")
            while self.log.count() > 200:
                self.log.takeItem(self.log.count() - 1)
        self.prev = {k: dict(v) for k, v in state.items()}
        self.state = state
        self.header.set_state(state, self.changed)
        self._fill_table()

    def _fill_table(self, *_):
        q = self.filter.text().strip().lower()
        only_active = self.chk_active.isChecked()
        sel = self.header.selected
        rows = []
        show_internal = self.chk_internal.isChecked()
        for bcm in sorted(self.state):
            info = self.state[bcm]
            if not info.get("header", True) and not show_internal:
                continue
            if only_active and info["mode"] in ("in", "none") and info["pull"] in (None, "pn") and not info.get("level"):
                continue
            hay = f"gpio{bcm} {bcm} {info['mode']} {info['func']} {info['pull'] or ''} {info.get('name', '')}".lower()
            if q and q not in hay:
                continue
            rows.append(bcm)
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for r, bcm in enumerate(rows):
            info = self.state[bcm]
            lvl = info.get("level")
            vals = [f"GPIO{bcm}", str(BCM_TO_PIN.get(bcm, "—")) if info.get("header", True) else _T("внутр."),
                    info["mode"], info["func"], info["pull"] or "—",
                    "—" if lvl is None else ("1 (HIGH)" if lvl else "0 (LOW)"), info.get("name", "")]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 5 and lvl is not None:
                    it.setForeground(QColor(kind_color("ok" if lvl else "dim")))
                if c == 2 and info["mode"] == "alt":
                    it.setForeground(QColor(kind_color("sys")))
                if self.changed.get(bcm, 0) > time.time():
                    it.setBackground(QColor(250, 204, 21, 60))
                self.table.setItem(r, c, it)
            if sel == bcm:
                self.table.selectRow(r)
        self.table.blockSignals(False)

    def _on_table_select(self):
        rows = self.table.selectionModel().selectedRows()
        if rows:
            txt = self.table.item(rows[0].row(), 0).text()
            self.header.selected = int(txt.replace("GPIO", ""))
            self.header.update()

    def _select_bcm(self, bcm):
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).text() == f"GPIO{bcm}":
                self.table.selectRow(r)
                return

    def copy_state(self):
        lines = [_T("GPIO\tПін\tРежим\tФункція\tПідтяжка\tРівень")]
        for bcm in sorted(self.state):
            i = self.state[bcm]
            if not i.get("header", True) and not self.chk_internal.isChecked():
                continue
            lines.append(f"GPIO{bcm}\t{BCM_TO_PIN.get(bcm, '')}\t{i['mode']}\t{i['func']}\t{i['pull'] or ''}\t{i.get('level')}")
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.status.setText(_T("Таблицю GPIO скопійовано в буфер обміну."))
