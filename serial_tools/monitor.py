"""Serial-монітор: термінал (Text/HEX), живий графік, аналізатор пакетів з перевіркою CRC, макроси."""

import codecs
from functools import lru_cache
import os
import re
import time
from collections import deque

from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QStackedWidget,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    EditableComboBox,
    FluentStyleSheet,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    ToolButton,
    TransparentPushButton,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from core import hints
from core.app_settings import settings
from core.i18n import _T, _TF
from core.theme import color, rgba, signature as theme_signature
from core.ui import (
    Card,
    EmptyState,
    PageHeader,
    StatusBadge,
    copy_text,
    escape_text_to_bytes,
    field,
    human_size,
    is_dark,
    kind_color,
    mono_font,
    parse_hex_bytes,
    set_secondary,
    theme_changed,
    theme_icon,
)
from core.widgets import HistoryLineEdit

from . import bytefmt, timefmt
from . import crc as crcmod
from .crash import format_frame
from .crash_panel import CrashPanel
from .multiport import MultiPortPanel
from .net_io import NetWorker
from .packet_model import PacketModel, hex_text
from .plotter import LivePlot, fmt_num, parse_line
from .ports import FAMILY_ICON, PortRegistry, PortWatcher
from .protocols.page import ProtocolPage
from .script_view import ScriptPanel
from .serial_io import BAUD_RATES, LINE_ENDING_KEYS, LINE_ENDINGS, SerialWorker
from .session_rec import BinLogger, ReplayWorker, SessionRecorder, TextLogger
from .sim.engine import SimWorker
from .ssh_serial import RemotePortLister, SshSerialWorker, describe_port, parse_ssh_url
from .stats import StreamStats, fmt_dur, fmt_rate
from .stats_view import StatsView
from .timefmt import REPLAY, TS_MODES, ts_mode_title
from .timeline import STATE_MARK, TimelineBar, TsData
from .trigger_view import TriggerPanel
from .triggers import TriggerEngine, beep

OWNER = _T("Serial-монітор")
ANSI_RE = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])")
ESP_LVL = re.compile(r"^\s*(?:\x1b\[[0-9;]*m)?([EWIDV]) \(\d+\)")
ERR_WORDS = re.compile(
    r"\b(error|err|fail(ed|ure)?|fatal|panic|abort(ed)?|exception|guru meditation|assert(ion)?|"
    r"brownout|hardfault|stack overflow|помилка)\b",
    re.IGNORECASE,
)
WARN_WORDS = re.compile(r"\b(warn(ing)?|timeout|retry|попередження)\b", re.IGNORECASE)
ANSI_KIND = {
    "31": "err",
    "91": "err",
    "33": "warn",
    "93": "warn",
    "32": "ok",
    "92": "ok",
    "36": "debug",
    "96": "debug",
    "34": "info",
    "94": "info",
    "35": "sys",
    "95": "sys",
}
ESP_KIND = {"E": "err", "W": "warn", "I": "ok", "D": "debug", "V": "debug"}
RAW_CAP = 4 * 1024 * 1024
BLOCK_STATE = {
    "err": 2,
    "warn": 1,
}  # QTextBlock.userState — для переходу до наступної помилки


def _rec_icon(active):
    """Іконка кнопки запису: червоне коло (готовий записувати) або квадрат «стоп» (іде запис), колір — з теми."""
    return _rec_icon_for(active, color("danger"))


@lru_cache(maxsize=8)
def _rec_icon_for(active, danger):
    size, dpr = 16, 2
    pm = QPixmap(QSize(size * dpr, size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(danger))
    if active:
        p.drawRoundedRect(QRectF(3, 3, 10, 10), 2, 2)
    else:
        p.drawEllipse(QRectF(3, 3, 10, 10))
    p.end()
    return QIcon(pm)


def classify(text):
    m = ESP_LVL.match(text)
    if m:
        return ESP_KIND[m.group(1)]
    for code_m in ANSI_RE.finditer(text):
        for code in code_m.group(1).split(";"):
            if code in ANSI_KIND:
                return ANSI_KIND[code]
    if ERR_WORDS.search(text):
        return "err"
    if WARN_WORDS.search(text):
        return "warn"
    return "rx"


def strip_ansi(text):
    return ANSI_RE.sub("", text)


def ts_str(ts):
    return timefmt.hms(ts)


REC_FORMATS = [
    ("serrec+log", ".serrec + .log"),
    ("serrec", ".serrec"),
    ("log", ".log"),
    ("bin", ".bin"),
]


def rec_dir():
    d = settings.get("serial_rec_dir") or ""
    if not d:
        from PyQt6.QtCore import QStandardPaths

        docs = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation
        ) or os.path.expanduser("~")
        d = os.path.join(docs, "dev-toolkit", "serial")
    return d


def _safe_name(port):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(port or ""))[-40:].strip(
        "_"
    )


class TextLines:
    """Байти → завершені рядки + незавершений «хвіст». Розуміє \\n, \\r\\n і \\r."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.partial = ""
        self.partial_ts = None
        self.last_cr = False

    def feed(self, data, ts):
        s = self.dec.decode(data)
        if not s:
            return []
        if self.last_cr and s.startswith("\n"):
            s = s[1:]
        self.last_cr = s.endswith("\r")
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        parts = s.split("\n")
        out = []
        if self.partial_ts is None and parts[0]:
            self.partial_ts = ts
        self.partial += parts[0]
        for p in parts[1:]:
            out.append((self.partial_ts or ts, self.partial))
            self.partial = p
            self.partial_ts = ts if p else None
        return out

    def flush(self):
        if not self.partial:
            return None
        r = (self.partial_ts, self.partial)
        self.partial, self.partial_ts = "", None
        return r

    def tail(self):
        return (self.partial_ts, self.partial) if self.partial else None


class HexRows:
    """Байти → рядки hex-дампу по 16; новий рядок при паузі > gap або зміні напряму."""

    def __init__(self, gap=0.02):
        self.gap = gap
        self.reset()

    def reset(self):
        self.row = bytearray()
        self.row_ts = None
        self.last_ts = 0.0
        self.dir = "rx"

    @staticmethod
    def fmt(row):
        hx = " ".join(f"{b:02X}" for b in row)
        asc = "".join(chr(b) if 32 <= b < 127 else "·" for b in row)
        return f"{hx:<47}  │{asc}"

    def feed(self, data, ts, direction="rx"):
        out = []
        if self.row and (ts - self.last_ts > self.gap or direction != self.dir):
            out.append((self.row_ts, self.fmt(self.row), self.dir))
            self.row = bytearray()
        self.dir = direction
        i, n = 0, len(data)
        while i < n:  # шматками до 16 байт, без циклу по кожному байту
            if not self.row:
                self.row_ts = ts
            take = min(16 - len(self.row), n - i)
            self.row += data[i : i + take]
            i += take
            if len(self.row) == 16:
                out.append((self.row_ts, self.fmt(self.row), direction))
                self.row = bytearray()
        self.last_ts = ts
        return out

    def tail(self):
        return (self.row_ts, self.fmt(self.row), self.dir) if self.row else None


class FrameSplitter:
    """Нарізка RX-потоку на пакети: за паузою (мс) або за байтом-роздільником."""

    def __init__(self):
        self.gap = 0.02
        self.delim = b""
        self.buf = bytearray()
        self.ts = None
        self.last = 0.0

    def feed(self, data, ts):
        out = []
        if self.buf and not self.delim and ts - self.last > self.gap:
            out.append((self.ts, bytes(self.buf)))
            self.buf = bytearray()
        if not self.buf and data:
            self.ts = ts
        if not self.delim:
            self.buf += data  # межі — лише за паузою між шматками
        else:
            start = len(self.buf)
            self.buf += data
            pos = max(0, start - len(self.delim) + 1)
            while True:
                i = self.buf.find(self.delim, pos)
                if i < 0:
                    break
                end = i + len(self.delim)
                out.append((self.ts, bytes(self.buf[:end])))
                del self.buf[:end]
                self.ts = ts
                pos = 0
        if len(self.buf) > 1 << 20:  # без роздільника в потоці — не тримати мегабайти
            out.append((self.ts, bytes(self.buf)))
            self.buf = bytearray()
        self.last = ts
        return out

    def idle(self, now):
        if self.buf and not self.delim and now - self.last > self.gap:
            r = (self.ts, bytes(self.buf))
            self.buf = bytearray()
            return r
        return None


class MacroDialog(QDialog):
    def __init__(self, macros, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Макроси"))
        self.resize(620, 380)
        lay = QVBoxLayout(self)
        hint = QLabel(
            _T(
                "Текст підтримує \\n, \\r, \\t, \\xNN. Позначте HEX, щоб задати сирі байти (напр. «AA 55 01 FF»)."
            )
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([_T("Назва"), _T("Дані"), "HEX"])
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        lay.addWidget(self.table, 1)
        for m in macros:
            self._add(m.get("name", ""), m.get("data", ""), m.get("hex", False))
        row = QHBoxLayout()
        b_add = PushButton(FIF.ADD, _T("Додати"))
        b_add.clicked.connect(lambda: self._add("", "", False))
        b_del = PushButton(FIF.DELETE, _T("Видалити"))
        b_del.clicked.connect(
            lambda: [
                self.table.removeRow(r)
                for r in sorted(
                    {i.row() for i in self.table.selectedIndexes()}, reverse=True
                )
            ]
        )
        row.addWidget(b_add)
        row.addWidget(b_del)
        row.addStretch(1)
        lay.addLayout(row)
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _add(self, name, data, is_hex):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(name))
        self.table.setItem(r, 1, QTableWidgetItem(data))
        it = QTableWidgetItem()
        it.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        it.setCheckState(Qt.CheckState.Checked if is_hex else Qt.CheckState.Unchecked)
        self.table.setItem(r, 2, it)

    def macros(self):
        out = []
        for r in range(self.table.rowCount()):
            name = (
                self.table.item(r, 0).text() if self.table.item(r, 0) else ""
            ).strip()
            data = self.table.item(r, 1).text() if self.table.item(r, 1) else ""
            if not name and not data:
                continue
            out.append(
                {
                    "name": name or data[:12],
                    "data": data,
                    "hex": self.table.item(r, 2).checkState() == Qt.CheckState.Checked,
                }
            )
        return out


class _ScriptIO:
    """Що скрипт може робити з портом монітора."""

    def __init__(self, page):
        self.p = page

    def send(self, data, shown=None):
        return self.p._send_bytes(data, shown)

    def encode(self, text, op):
        if op == "hex":
            return parse_hex_bytes(text)
        data = escape_text_to_bytes(text)
        if op == "send":
            data += LINE_ENDINGS.get(self.p.eol_combo.currentText(), b"")
        return data

    def set_line(self, name, on):
        (self.p.chk_dtr if name == "dtr" else self.p.chk_rts).setChecked(on)

    def reset(self, style):
        if self.p.worker:
            self.p._reset("arduino" if style.startswith("ard") else "esp")

    def mark(self, text):
        self.p._sys(f"📍 {text}", "warn")


class SerialMonitorPage(QWidget):
    status_changed = pyqtSignal(str, str)  # текст, стан: idle | online | lost
    notify = pyqtSignal(str, str, str)  # title, text, kind
    open_simulator = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker = None
        self._rec = None  # .serrec — для відтворення з тими самими паузами
        self._tlog = None  # .log — рядки з датою й часом прийому
        self._blog = None  # .bin — сирі байти
        self._rec_started = None
        self._rec_paths = []
        self._session_t0 = (
            None  # перший байт поточного з'єднання — для режиму «від підключення»
        )
        self._prev_line_ts = None
        self._rec_auto = False
        self.watcher = PortWatcher.instance()
        self.registry = PortRegistry.instance()
        self.raw = deque()
        self.raw_size = 0
        self.pending = []
        self.disp_text = TextLines()
        self.disp_hex = HexRows()
        self.line_text = TextLines()
        self.frames = FrameSplitter()
        self.frame_count = 0
        self._need_block = False
        self._tail_active = False
        self._suspended_for = None
        self._want_reconnect = None
        self._rate_rx = deque(maxlen=5)
        self._last_rx_total = 0
        self._rx_total = 0
        self._tx_total = 0
        self._lines_total = 0
        self.paused = False
        self._plot_dirty = False
        self.stats = StreamStats()
        self._lost_before = False
        self._markers = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        header = PageHeader(
            "📟",
            _T("Serial-монітор"),
            _T("Читання/запис UART, графіки, пакети з CRC, макроси"),
        )
        self.chip_state = StatusBadge(_T("Відключено"), "neutral")
        header.right.addWidget(
            self._build_rec_control(), 0, Qt.AlignmentFlag.AlignVCenter
        )
        header.right.addWidget(self.chip_state, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(header)
        root.addWidget(self._build_conn_bar())

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(
            self._build_terminal(), theme_icon(FIF.COMMAND_PROMPT), _T("Термінал")
        )
        self.tabs.addTab(self._build_plot(), theme_icon(FIF.MARKET), _T("Графік"))
        self.tabs.addTab(
            self._build_packets(), theme_icon(FIF.ZIP_FOLDER), _T("Пакети")
        )
        self.stats_view = StatsView(self.stats)
        self.stats_view.reset_requested.connect(self._reset_stats)
        self.tabs.addTab(self.stats_view, theme_icon(FIF.PIE_SINGLE), _T("Статистика"))
        self.line_listeners = []  # f(ts, text) — кожен повний рядок (міст Serial → ROS 2 тощо)
        self.proto = ProtocolPage()
        self.proto.send_bytes.connect(self._proto_send)
        self.proto.apply_port.connect(self._proto_port)
        self.tabs.addTab(self.proto, theme_icon(FIF.APPLICATION), _T("Протоколи"))
        self.crash = CrashPanel()
        self.crash.decoded.connect(self._on_crash_decoded)
        self.crash.count_changed.connect(
            lambda n: self.tabs.setTabText(
                self.tabs.indexOf(self.crash), _TF("Збої ({0})", n) if n else _T("Збої")
            )
        )
        self.tabs.addTab(self.crash, theme_icon(FIF.ASTERISK), _T("Збої"))
        self.triggers = TriggerEngine(parent=self)
        self.triggers.fired.connect(self._on_trigger)
        self.trig_panel = TriggerPanel(self.triggers)
        self.trig_panel.changed.connect(
            lambda _r: self.tabs.setTabText(
                self.tabs.indexOf(self.trig_panel), self.trig_panel.count_text()
            )
        )
        self.tabs.addTab(
            self.trig_panel, theme_icon(FIF.RINGER), self.trig_panel.count_text()
        )
        self.script_panel = ScriptPanel(_ScriptIO(self))
        self.tabs.addTab(self.script_panel, theme_icon(FIF.CODE), _T("Скрипти"))
        self.multi = MultiPortPanel(send_main=lambda d: self._send_bytes(d))
        self.tabs.addTab(self.multi, theme_icon(FIF.TILES), _T("Кілька портів"))
        self.proto.listeners.append(self._on_proto_msgs)
        self._last_rx_ts = None
        self.proto.plot_samples.connect(self._proto_plot)
        self.tabs.currentChanged.connect(self._on_tab)
        root.addWidget(self.tabs, 1)
        root.addLayout(self._build_status_bar())
        root.addWidget(self._build_send_bar())

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(40)
        self._flush_timer.timeout.connect(self._flush)
        self._flush_timer.start()
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._update_stats)
        self._stats_timer.start()
        self._repeat_timer = QTimer(self)
        self._repeat_timer.timeout.connect(self.send_current)
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setInterval(800)
        self._reconnect_timer.timeout.connect(self._try_reconnect)

        self.watcher.changed.connect(self._on_ports)
        self.registry.release_requested.connect(self._on_release_requested)
        self.registry.reclaim_allowed.connect(self._on_reclaim)
        self._on_ports(self.watcher.ports)
        self._set_connected_ui(False)
        # Перемальовувати термінал лише коли змінилось те, що впливає на вигляд (тема, акцент, ліміт рядків) —
        # раніше будь-яке налаштування будь-де в програмі перемальовувало весь буфер (до 4 МБ) → затримки.
        self._render_key = self._render_settings()
        settings.changed.connect(self._on_settings_changed)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.clear_terminal)
        QShortcut(QKeySequence("Ctrl+M"), self, activated=self.add_marker)
        QShortcut(QKeySequence("F8"), self, activated=lambda: self.jump_to("err"))
        QShortcut(
            QKeySequence("Shift+F8"),
            self,
            activated=lambda: self.jump_to("err", backward=True),
        )

    # =============================== UI ===============================
    def _build_conn_bar(self):
        card = Card()
        row = QHBoxLayout()
        row.setSpacing(8)

        def fw(label, widget, stretch=0):
            w = QWidget()
            lay = field(label, widget)
            lay.setContentsMargins(0, 0, 0, 0)
            w.setLayout(lay)
            row.addWidget(w, stretch)
            return w

        self.mode_combo = ComboBox()
        for k, v, ic in (
            ("serial", "USB / COM", FIF.CONNECT),
            ("ssh", _T("Порт плати по SSH"), FIF.COMMAND_PROMPT),
            ("tcp", _T("TCP-клієнт"), FIF.GLOBE),
            ("tcpserver", _T("TCP-сервер"), FIF.GLOBE),
            ("udp", "UDP", FIF.WIFI),
            ("rfc2217", "RFC2217", FIF.GLOBE),
            ("sim", _T("Симулятор"), FIF.ROBOT),
            ("replay", _T("Відтворення запису"), FIF.PLAY),
        ):
            self.mode_combo.addItem(v, ic, userData=k)
        self.mode_combo.setToolTip(
            _T(
                "USB / COM — звичайний послідовний порт.\n"
                "Порт плати по SSH — USB-UART, підключений до Raspberry Pi / іншої Linux-плати; "
                "на платі потрібен лише python3.\n"
                "TCP-клієнт — WiFi-UART мости (ESP-Link, ser2net raw, ESP32 «telnet»), порт 23/2323/8880.\n"
                "TCP-сервер — пристрій сам підключається до цього ПК.\n"
                "UDP — MAVLink (SITL, телеметрія по Wi-Fi: слухати 14550), NMEA (10110).\n"
                "RFC2217 — віддалений COM-порт з керуванням швидкістю/DTR/RTS (ser2net telnet, ESP-Link).\n"
                "Симулятор — віртуальний пристрій (GPS, CRSF, MAVLink, MSP, Modbus, свій протокол…) без заліза.\n"
                "Відтворення — програти записану сесію (.serrec) з тими самими таймінгами."
            )
        )
        self._w_mode = fw(_T("Підключення"), self.mode_combo)
        self.port_combo = EditableComboBox()
        self.port_combo.setPlaceholderText(_T("/dev/ttyUSB0 або COM3"))
        self.port_combo.setMinimumWidth(220)
        self._w_port = fw(_T("Порт"), self.port_combo, 3)
        self.btn_refresh = ToolButton(FIF.SYNC)
        self.btn_refresh.setToolTip(_T("Оновити список портів"))
        self.btn_refresh.clicked.connect(self.watcher.poll)
        self._w_refresh = fw(" ", self.btn_refresh)
        self.ssh_profile_combo = ComboBox()
        self.ssh_profile_combo.setMinimumWidth(180)
        self.ssh_profile_combo.setToolTip(
            _T("Профіль з розділу SSH & SFTP: до якої плати підключатися")
        )
        self.ssh_profile_combo.currentIndexChanged.connect(self._on_ssh_profile)
        self._w_ssh_profile = fw(_T("SSH-плата"), self.ssh_profile_combo, 1)
        self.ssh_port_combo = EditableComboBox()
        self.ssh_port_combo.setPlaceholderText(_T("/dev/ttyUSB0 на платі"))
        self.ssh_port_combo.setMinimumWidth(280)
        self._w_ssh_port = fw(_T("Порт на платі"), self.ssh_port_combo, 3)
        self.btn_ssh_refresh = ToolButton(FIF.SYNC)
        self.btn_ssh_refresh.setToolTip(_T("Знайти послідовні порти на платі"))
        self.btn_ssh_refresh.clicked.connect(self.refresh_ssh_ports)
        self._w_ssh_refresh = fw(" ", self.btn_ssh_refresh)
        self._ssh_lister = None
        self._ssh_ports = {}
        self.host_edit = EditableComboBox()
        self.host_edit.setPlaceholderText(_T("192.168.4.1 або esp-link.local"))
        self.host_edit.addItems(
            [h for h in (settings.get("serial_net_hosts") or []) if h]
        )
        self.host_edit.setText(settings.get("serial_net_host") or "")
        self.host_edit.setMinimumWidth(220)
        self._w_host = fw(_T("Адреса (IP / ім'я)"), self.host_edit, 3)
        self.rport_spin = SpinBox()
        self.rport_spin.setRange(0, 65535)
        self.rport_spin.setValue(int(settings.get("serial_net_port") or 23))
        self.rport_spin.setToolTip(
            _T("Порт пристрою. UDP: 0 — відповідати тому, хто надіслав дані")
        )
        self._w_rport = fw(_T("Порт"), self.rport_spin)
        self.lport_spin = SpinBox()
        self.lport_spin.setRange(0, 65535)
        self.lport_spin.setValue(int(settings.get("serial_net_local") or 14550))
        self.lport_spin.setToolTip(
            _T("Локальний порт, який слухає програма (MAVLink: 14550, NMEA: 10110)")
        )
        self._w_lport = fw(_T("Слухати порт"), self.lport_spin)
        self.sim_combo = ComboBox()
        self.sim_combo.setMinimumWidth(260)
        self._w_sim = fw(_T("Сценарій симуляції"), self.sim_combo, 3)
        self.btn_sim_edit = PushButton(FIF.SETTING, _T("Сценарії…"))
        self.btn_sim_edit.setToolTip(
            _T("Створити / змінити сценарії на сторінці «Симулятор пристроїв»")
        )
        self.btn_sim_edit.clicked.connect(self.open_simulator.emit)
        self._w_sim_edit = fw(" ", self.btn_sim_edit)
        self.replay_edit = EditableComboBox()
        self.replay_edit.setPlaceholderText(_T("файл запису .serrec (або .log / .bin)"))
        self.replay_edit.addItems(
            [p for p in (settings.get("serial_replay_recent") or []) if p]
        )
        self.replay_edit.setText(settings.get("serial_replay_file") or "")
        self.replay_edit.setMinimumWidth(300)
        self._w_replay = fw(_T("Запис"), self.replay_edit, 3)
        self.btn_replay_pick = ToolButton(FIF.FOLDER)
        self.btn_replay_pick.clicked.connect(self._pick_replay)
        self._w_replay_pick = fw(" ", self.btn_replay_pick)
        self.replay_speed = ComboBox()
        for k, v in (
            (0.25, "×0.25"),
            (0.5, "×0.5"),
            (1.0, _T("×1 (реальний час)")),
            (2.0, "×2"),
            (5.0, "×5"),
            (20.0, "×20"),
            (0.0, _T("максимально")),
        ):
            self.replay_speed.addItem(v, userData=k)
        self.replay_speed.setCurrentIndex(2)
        self._w_replay_speed = fw(_T("Швидкість"), self.replay_speed)
        self.baud_combo = EditableComboBox()
        self.baud_combo.addItems([str(b) for b in BAUD_RATES])
        self.baud_combo.setText(str(settings.get("serial_baud")))
        self.baud_combo.setMinimumWidth(120)
        self._w_baud = fw(_T("Швидкість"), self.baud_combo, 1)
        self.bits_combo = ComboBox()
        self.bits_combo.addItems(["8", "7", "6", "5"])
        self.bits_combo.setCurrentText(str(settings.get("serial_databits")))
        self._w_bits = fw(_T("Біти"), self.bits_combo)
        self.parity_combo = ComboBox()
        for k, v in (
            ("N", "None"),
            ("E", "Even"),
            ("O", "Odd"),
            ("M", "Mark"),
            ("S", "Space"),
        ):
            self.parity_combo.addItem(v, userData=k)
        self.parity_combo.setCurrentIndex(
            ["N", "E", "O", "M", "S"].index(settings.get("serial_parity") or "N")
        )
        self._w_parity = fw(_T("Парність"), self.parity_combo)
        self.stop_combo = ComboBox()
        self.stop_combo.addItems(["1", "1.5", "2"])
        self.stop_combo.setCurrentText(str(settings.get("serial_stopbits")))
        self._w_stop = fw(_T("Стоп"), self.stop_combo)
        self.flow_combo = ComboBox()
        for k, v in (
            ("none", _T("Немає")),
            ("rtscts", "RTS/CTS"),
            ("xonxoff", "XON/XOFF"),
            ("dsrdtr", "DSR/DTR"),
        ):
            self.flow_combo.addItem(v, userData=k)
        self.flow_combo.setCurrentIndex(
            ["none", "rtscts", "xonxoff", "dsrdtr"].index(
                settings.get("serial_flow") or "none"
            )
        )
        self._w_flow = fw(_T("Потік"), self.flow_combo)
        self.btn_connect = PrimaryPushButton(_T("Підключити"))
        self.btn_connect.setMinimumWidth(140)
        self.btn_connect.clicked.connect(self.toggle_connection)
        fw(" ", self.btn_connect)
        card.body.addLayout(row)
        mode = settings.get("serial_conn_mode") or "serial"
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(mode)))
        self.mode_combo.currentIndexChanged.connect(self._on_mode)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.chk_dtr = CheckBox("DTR")
        self.chk_rts = CheckBox("RTS")
        self.chk_dtr.setToolTip(
            _T(
                "Data Terminal Ready. Для нативного USB (RP2040, Leonardo, STM32 CDC, ESP32-S3 CDC)\n"
                "часто треба увімкнути, інакше плата не надсилає даних."
            )
        )
        self.chk_rts.setToolTip(
            _T("Request To Send. На ESP32 DevKit RTS керує EN (reset).")
        )
        self.chk_dtr.toggled.connect(lambda v: self.worker and self.worker.set_dtr(v))
        self.chk_rts.toggled.connect(lambda v: self.worker and self.worker.set_rts(v))
        row2.addWidget(self.chk_dtr)
        row2.addWidget(self.chk_rts)
        self.btn_reset = PushButton(FIF.SYNC, _T("Reset плати"))
        m = QMenu(self)
        m.addAction("ESP32 / ESP8266 (RTS→EN)", lambda: self._reset("esp"))
        m.addAction(_T("Arduino (імпульс DTR)"), lambda: self._reset("arduino"))
        m.addAction(_T("Надіслати BREAK"), self._send_break)
        self.btn_reset.setMenu(m)
        row2.addWidget(self.btn_reset)
        self.chk_autoreconnect = CheckBox(_T("Автоперепідключення"))
        self.chk_autoreconnect.setChecked(True)
        self.chk_autoreconnect.setToolTip(
            _T(
                "Якщо плату відключили/перезавантажили (USB перепідключився) або обірвалось "
                "мережеве з'єднання — підключитися знову"
            )
        )
        row2.addWidget(self.chk_autoreconnect)
        self.chk_replay_loop = CheckBox(_T("По колу"))
        self.chk_replay_tx = CheckBox(_T("Разом з TX"))
        self.chk_replay_tx.setToolTip(_T("Показувати і надіслані тоді дані (як RX)"))
        row2.addWidget(self.chk_replay_loop)
        row2.addWidget(self.chk_replay_tx)
        self.btn_replay_pause = TransparentToolButton(FIF.PAUSE)
        self.btn_replay_pause.setCheckable(True)
        self.btn_replay_pause.setToolTip(_T("Пауза / продовжити відтворення"))
        self.btn_replay_pause.toggled.connect(self._replay_pause)
        row2.addWidget(self.btn_replay_pause)
        from PyQt6.QtWidgets import QSlider

        self.replay_slider = QSlider(Qt.Orientation.Horizontal)
        self.replay_slider.setRange(0, 1000)
        self.replay_slider.setMinimumWidth(240)
        self.replay_slider.sliderReleased.connect(
            lambda: (
                isinstance(self.worker, ReplayWorker)
                and self.worker.seek(self.replay_slider.value() / 1000)
            )
        )
        row2.addWidget(self.replay_slider, 2)
        self.lbl_replay = QLabel("")
        row2.addWidget(self.lbl_replay)
        self.lbl_port_info = set_secondary(CaptionLabel(""))
        row2.addWidget(self.lbl_port_info, 1)
        self.lbl_lines = set_secondary(CaptionLabel(""))
        row2.addWidget(self.lbl_lines)
        card.body.addLayout(row2)
        self.port_combo.currentIndexChanged.connect(self._on_port_selected)
        self._on_mode()
        return card

    def heightForWidth(self, width):
        # Оболонка кладе сторінку в QScrollArea, а та бере висоту з heightForWidth (= «бажана» висота вкладок
        # з перенесенням рядків) — на 768 px рядок відправки опинявся під краєм. Беремо мінімальну висоту.
        return self.minimumSizeHint().height()

    def conn_mode(self):
        return self.mode_combo.currentData() or "serial"

    def _on_mode(self, *_):
        m = self.conn_mode()
        net = m in ("tcp", "tcpserver", "udp", "rfc2217")
        self._w_port.setVisible(m == "serial")
        self._w_refresh.setVisible(m == "serial")
        for w in (self._w_ssh_profile, self._w_ssh_port, self._w_ssh_refresh):
            w.setVisible(m == "ssh")
        if m == "ssh":
            self.reload_ssh_profiles()
        self._w_host.setVisible(m in ("tcp", "udp", "rfc2217"))
        self._w_rport.setVisible(m in ("tcp", "udp", "rfc2217"))
        self._w_lport.setVisible(m in ("udp", "tcpserver"))
        for w in (self._w_sim, self._w_sim_edit):
            w.setVisible(m == "sim")
        for w in (
            self._w_replay,
            self._w_replay_pick,
            self._w_replay_speed,
            self.chk_replay_loop,
            self.chk_replay_tx,
            self.btn_replay_pause,
            self.replay_slider,
            self.lbl_replay,
        ):
            w.setVisible(m == "replay")
        if m == "sim":
            self.reload_scenarios()
        self.chk_autoreconnect.setVisible(m not in ("sim", "replay"))
        for w in (
            self._w_baud,
            self._w_bits,
            self._w_parity,
            self._w_stop,
            self._w_flow,
        ):
            w.setVisible(m in ("serial", "rfc2217", "ssh"))
        for w in (self.chk_dtr, self.chk_rts, self.btn_reset):
            w.setVisible(m in ("serial", "rfc2217", "ssh"))
        self._w_host.findChildren(QLabel)[0].setText(
            _T("Адреса пристрою (необов'язково)")
            if m == "udp"
            else _T("Адреса (IP / ім'я)")
        )
        if m == "udp" and not self.host_edit.text().strip():
            self.rport_spin.setValue(0)
        hints = {
            "tcp": _T(
                "WiFi-UART міст / ser2net (raw) / сокет-сервер на пристрої. Типові порти: 23, 2323, 8880."
            ),
            "tcpserver": _T(
                "Програма слухає порт; пристрій (ESP, модем) підключається сам. Один клієнт одночасно."
            ),
            "udp": _T(
                "Слухаємо локальний порт; відповіді — на вказану адресу або тому, хто надіслав дані останнім. "
                "MAVLink: 14550, NMEA: 10110."
            ),
            "ssh": _T(
                "Порт відкривається на самій платі через SSH (python3, нічого встановлювати не треба). "
                "Працюють графіки, пакети, протоколи, Reset і DTR/RTS."
            ),
            "rfc2217": _T(
                "Віддалений COM-порт з керуванням швидкістю, DTR/RTS (ser2net у режимі telnet, ESP-Link)."
            ),
            "sim": _T(
                "Віртуальний пристрій: дані генеруються програмою, протокол вмикається сам. Ваші команди йдуть «пристрою»."
            ),
            "replay": _T(
                "Програвання запису з тими самими паузами. Записати сесію: кнопка «Записувати» вгорі (формат .serrec)."
            ),
        }
        if net or m in ("sim", "replay", "ssh"):
            self.lbl_port_info.setText(hints[m])
        else:
            self._on_port_selected()
        settings.put(serial_conn_mode=m)

    def _build_terminal(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.view_combo = ComboBox()
        self.view_combo.addItem(_T("Текст"), userData="text")
        self.view_combo.addItem(_T("HEX-дамп"), userData="hex")
        self.view_combo.setCurrentIndex(
            1 if settings.get("serial_view") == "hex" else 0
        )
        self.view_combo.currentIndexChanged.connect(
            lambda: (
                settings.put(serial_view=self.view_combo.currentData()),
                self._rerender(),
            )
        )
        bar.addWidget(self.view_combo)
        self.ts_combo = ComboBox()
        for k, ex in TS_MODES:
            self.ts_combo.addItem(ts_mode_title(k), FIF.DATE_TIME, userData=k)
        mode = settings.get("serial_ts_mode") or (
            "time" if settings.get("serial_timestamps") else "off"
        )
        self.ts_combo.setCurrentIndex(max(0, self.ts_combo.findData(mode)))
        self.ts_combo.setToolTip(
            _T(
                "Мітка часу кожного рядка — коли його прийнято.\n"
                "При відтворенні запису показується справжній час прийому, а не час програвання."
            )
            + "\n\n"
            + "\n".join(f"{ts_mode_title(k)}: {ex}" for k, ex in TS_MODES if k != "off")
        )
        self.ts_combo.currentIndexChanged.connect(
            lambda: (
                settings.put(serial_ts_mode=self.ts_combo.currentData()),
                self._rerender(),
            )
        )
        bar.addWidget(self.ts_combo)
        self.chk_hl = CheckBox(_T("Підсвічування"))
        self.chk_hl.setToolTip(
            _T(
                "Кольори рівнів логів ESP-IDF (E/W/I/D), ANSI-кольори, слова error/warning"
            )
        )
        self.chk_hl.setChecked(bool(settings.get("serial_highlight")))
        self.chk_hl.toggled.connect(
            lambda v: (settings.put(serial_highlight=v), self._rerender())
        )
        bar.addWidget(self.chk_hl)
        self.chk_echo = CheckBox(_T("Відправлене"))
        self.chk_echo.setChecked(True)
        self.chk_echo.setToolTip(_T("Показувати надіслані дані (→)"))
        self.chk_echo.toggled.connect(lambda _: self._rerender())
        bar.addWidget(self.chk_echo)
        self.chk_autoscroll = CheckBox(_T("Автопрокрутка"))
        self.chk_autoscroll.setChecked(True)
        bar.addWidget(self.chk_autoscroll)
        self.chk_wrap = CheckBox(_T("Перенос"))
        self.chk_wrap.setChecked(True)
        self.chk_wrap.toggled.connect(
            lambda v: self.term.setLineWrapMode(
                QPlainTextEdit.LineWrapMode.WidgetWidth
                if v
                else QPlainTextEdit.LineWrapMode.NoWrap
            )
        )
        # Галочки вигляду — у спадному меню, щоб панель не була перевантажена
        self.btn_view = PushButton(FIF.VIEW, _T("Вигляд"))
        self.btn_view.setToolTip(
            _T("Підсвічування рівнів, відправлене, автопрокрутка, перенос рядків")
        )
        vm = QMenu(self)
        for chk in (self.chk_hl, self.chk_echo, self.chk_autoscroll, self.chk_wrap):
            bar.removeWidget(chk)
            wa = QWidgetAction(vm)
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(10, 4, 10, 4)
            hl.addWidget(chk)
            wa.setDefaultWidget(holder)
            vm.addAction(wa)
        vm.addSeparator()
        vm.addAction(theme_icon(FIF.PIN), _T("Додати мітку (Ctrl+M)"), self.add_marker)
        self.btn_view.setMenu(vm)
        bar.addWidget(self.btn_view)
        bar.addStretch(1)
        self.filter_edit = LineEdit()
        self.filter_edit.setPlaceholderText(_T("Фільтр рядків (re:… для regex)"))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumWidth(140)
        self.filter_edit.setMaximumWidth(240)
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(250)
        self._filter_timer.timeout.connect(self._rerender)
        self.filter_edit.textChanged.connect(lambda _: self._filter_timer.start())
        bar.addWidget(self.filter_edit)
        self.search_edit = LineEdit()
        self.search_edit.setPlaceholderText(_T("Пошук… (Enter)"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(110)
        self.search_edit.setMaximumWidth(190)
        self.search_edit.textChanged.connect(self._highlight_search)
        self.search_edit.returnPressed.connect(lambda: self._find(False))
        bar.addWidget(self.search_edit)
        b_up = TransparentToolButton(FIF.UP)
        b_up.setToolTip(_T("Попередній збіг"))
        b_up.clicked.connect(lambda: self._find(True))
        b_dn = TransparentToolButton(FIF.DOWN)
        b_dn.setToolTip(_T("Наступний збіг (Enter)"))
        b_dn.clicked.connect(lambda: self._find(False))
        bar.addWidget(b_up)
        bar.addWidget(b_dn)
        self.btn_pause = PushButton(FIF.PAUSE, _T("Пауза"))
        self.btn_pause.setCheckable(True)
        self.btn_pause.toggled.connect(self._toggle_pause)
        bar.addWidget(self.btn_pause)
        b_clear = TransparentToolButton(FIF.BROOM)
        b_clear.setToolTip(_T("Очистити термінал (Ctrl+L)"))
        b_clear.clicked.connect(self.clear_terminal)
        bar.addWidget(b_clear)
        b_save = TransparentToolButton(FIF.SAVE)
        b_save.setToolTip(
            _T("Зберегти вміст термінала (з часом прийому кожного рядка) / сирі дані")
        )
        b_save.clicked.connect(self._save_buffer)
        bar.addWidget(b_save)
        lay.addLayout(bar)

        self.term = QPlainTextEdit()
        self.term.setReadOnly(True)
        self.term.setFont(mono_font(11))
        self.term.setMaximumBlockCount(int(settings.get("serial_max_lines") or 20000))
        self.term.setUndoRedoEnabled(False)
        self.term.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.term.customContextMenuRequested.connect(self._term_menu)
        # порожній стан замість чорного прямокутника, поки нічого не підключено й не прийнято
        self.term_empty = EmptyState(
            FIF.CONNECT,
            _T("Немає підключення"),
            _T(
                "Оберіть порт і швидкість угорі й натисніть «Підключити» — прийняті дані "
                "з'являться тут."
            ),
            _T("Підключити"),
        )
        # та сама дія, що й у головної кнопки: поки йде підключення, вона вимкнена — і ця теж
        self.term_empty.action_clicked.connect(self.btn_connect.click)
        self.btn_connect.installEventFilter(self)
        self.term_stack = QStackedWidget()
        self.term_stack.addWidget(self.term_empty)
        self.term_stack.addWidget(self.term)
        lay.addWidget(self.term_stack, 1)
        self.timeline = TimelineBar(self.term)
        self.timeline.jumped.connect(lambda _n: self.chk_autoscroll.setChecked(False))
        lay.addWidget(self.timeline)
        return w

    def _build_plot(self):
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.plot = LivePlot(int(settings.get("serial_plot_points") or 500))
        self.plot.series_added.connect(self._on_series_added)
        split.addWidget(self.plot)
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(8, 0, 0, 0)
        self.series_list = QListWidget()
        self.series_list.itemChanged.connect(
            lambda it: self.plot.set_visible(
                it.data(Qt.ItemDataRole.UserRole),
                it.checkState() == Qt.CheckState.Checked,
            )
        )
        sl.addWidget(
            set_secondary(CaptionLabel(_T("Серії (зніміть позначку, щоб сховати):")))
        )
        sl.addWidget(self.series_list, 1)
        self.stats_label = QLabel("")
        self.stats_label.setFont(mono_font(9.5))
        self.stats_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.stats_label.setWordWrap(True)
        sl.addWidget(self.stats_label)
        r = QHBoxLayout()
        self.pts_spin = SpinBox()
        self.pts_spin.setRange(50, 20000)
        self.pts_spin.setValue(self.plot.max_points)
        self.pts_spin.valueChanged.connect(
            lambda v: (self.plot.set_max_points(v), settings.put(serial_plot_points=v))
        )
        r.addLayout(field(_T("Точок у вікні"), self.pts_spin))
        sl.addLayout(r)
        self.chk_named = CheckBox(_T("Лише іменовані (a:1, b=2)"))
        self.chk_named.setToolTip(
            _T(
                "Ігнорувати рядки без «назва:значення» — зручно, коли в потоці є звичайні логи"
            )
        )
        sl.addWidget(self.chk_named)
        self.plot_filter = LineEdit()
        self.plot_filter.setPlaceholderText(_T("Лише рядки з… (напр. DATA або re:^>)"))
        sl.addWidget(self.plot_filter)
        r2 = QHBoxLayout()
        self.btn_plot_pause = TransparentToolButton(FIF.PAUSE)
        self.btn_plot_pause.setCheckable(True)
        self.btn_plot_pause.setToolTip(
            _T("Зупинити графік (дані далі йдуть у термінал)")
        )
        self.btn_plot_pause.toggled.connect(lambda v: setattr(self.plot, "paused", v))
        b_cl = TransparentToolButton(FIF.BROOM)
        b_cl.setToolTip(_T("Очистити графік"))
        b_cl.clicked.connect(self._clear_plot)
        b_csv = PushButton(FIF.SAVE, "CSV")
        b_csv.setToolTip(_T("Експорт даних графіка в CSV"))
        b_csv.clicked.connect(self._export_csv)
        b_png = PushButton(FIF.PHOTO, "PNG")
        b_png.setToolTip(_T("Зберегти картинку графіка"))
        b_png.clicked.connect(self._export_png)
        for b in (self.btn_plot_pause, b_cl, b_csv, b_png):
            r2.addWidget(b)
        r2.addStretch(1)
        sl.addLayout(r2)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 260])
        lay.addWidget(split)
        return w

    def _build_packets(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.gap_spin = SpinBox()
        self.gap_spin.setRange(1, 5000)
        self.gap_spin.setValue(int(settings.get("serial_frame_gap_ms") or 20))
        self.gap_spin.valueChanged.connect(self._apply_frame_cfg)
        self.gap_spin.setToolTip(
            _T("Пауза між пакетами, мс: тиша довша за неї закінчує пакет")
        )
        bar.addLayout(field(_T("Пауза, мс"), self.gap_spin))
        self.delim_edit = LineEdit()
        self.delim_edit.setPlaceholderText(_T("0A, 7E… або за паузою"))
        self.delim_edit.setToolTip(
            _T(
                "Байт(и) кінця пакета в HEX, напр. 0A або 7E. Порожньо — пакет закінчує пауза"
            )
        )
        self.delim_edit.setMinimumWidth(120)
        self.delim_edit.setMaximumWidth(200)
        self.delim_edit.editingFinished.connect(self._apply_frame_cfg)
        bar.addLayout(field(_T("Кінець (HEX)"), self.delim_edit))
        self.pk_crc = ComboBox()
        self.pk_crc.addItem(_T("— без перевірки —"), userData=None)
        for s in crcmod.CATALOG:
            self.pk_crc.addItem(s.name, userData=("crc", s.name))
        for n, wbits, _f, _note in crcmod.CHECKSUMS[:3]:
            self.pk_crc.addItem(n, userData=("sum", n))
        self.pk_crc.setMinimumWidth(170)
        self.pk_crc.currentIndexChanged.connect(self._recheck_packets)
        self.pk_crc.setToolTip(_T("CRC в кінці пакета"))
        bar.addLayout(field(_T("CRC в кінці"), self.pk_crc))
        self.pk_order = ComboBox()
        self.pk_order.addItem("LE", userData="little")
        self.pk_order.addItem("BE", userData="big")
        self.pk_order.setToolTip(_T("LE — молодший байт першим, BE — старший першим"))
        self.pk_order.currentIndexChanged.connect(self._recheck_packets)
        bar.addLayout(field(_T("Порядок"), self.pk_order))
        self.pk_skip = SpinBox()
        self.pk_skip.setRange(0, 64)
        self.pk_skip.setToolTip(
            _T("Скільки байтів на початку пакета (заголовок / sync) не входить у CRC")
        )
        self.pk_skip.valueChanged.connect(self._recheck_packets)
        bar.addLayout(field(_T("Пропуск"), self.pk_skip))
        self.pk_tail = SpinBox()
        self.pk_tail.setRange(0, 64)
        self.pk_tail.setToolTip(
            _T("Байти після CRC (напр. роздільник \\n), які не входять у CRC")
        )
        self.pk_tail.valueChanged.connect(self._recheck_packets)
        bar.addLayout(field(_T("Після CRC"), self.pk_tail))
        bar.addStretch(1)
        b = PushButton(FIF.BROOM, _T("Очистити"))
        b.clicked.connect(self._clear_packets)
        bar.addLayout(field(" ", b))
        lay.addLayout(bar)
        self.pk_summary = set_secondary(CaptionLabel(_T("Пакетів: 0")))
        lay.addWidget(self.pk_summary)
        self.pk_model = PacketModel(
            int(settings.get("serial_packets_max") or 20000), self
        )
        self.pk_table = QTableView()
        self.pk_table.setModel(self.pk_model)
        self.pk_table.verticalHeader().setDefaultSectionSize(22)
        hh = self.pk_table.horizontalHeader()
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for i, wdt in ((0, 60), (1, 110), (2, 70), (3, 60), (5, 200), (6, 150)):
            self.pk_table.setColumnWidth(i, wdt)
        self.pk_table.verticalHeader().setVisible(False)
        self.pk_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pk_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.pk_table.setFont(mono_font(10))
        self.pk_table.doubleClicked.connect(self._copy_packet)
        self.pk_table.setToolTip(
            _T(
                "Подвійний клік або Ctrl+C — скопіювати HEX виділених пакетів; права кнопка — "
                "інші формати, надіслати знову"
            )
        )
        self.pk_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.pk_table.customContextMenuRequested.connect(self._packet_menu)
        QShortcut(
            QKeySequence.StandardKey.Copy,
            self.pk_table,
            activated=lambda: (
                copy_text(bytefmt.fmt(self.selected_packets(), "hex"))
                if self.selected_packets()
                else None
            ),
        )
        lay.addWidget(self.pk_table, 1)
        self._pk_tab = w
        self._apply_frame_cfg()
        self._recheck_packets()
        return w

    def _build_send_bar(self):
        card = Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.send_edit = HistoryLineEdit()
        self.send_edit.setPlaceholderText(
            _T("Дані для відправки…  (↑/↓ — історія, Ctrl+C — надіслати ETX 0x03)")
        )
        self.send_edit.history = list(settings.get("serial_history") or [])[-200:]
        self.send_edit.returnPressed.connect(self.send_current)
        self.send_edit.interrupt_requested.connect(
            lambda: self._send_bytes(b"\x03", "^C")
        )
        self.send_edit.setFont(mono_font(10.5))
        self.send_edit.textChanged.connect(lambda _: self._update_send_preview())
        row.addWidget(self.send_edit, 1)
        self.btn_hist = ToolButton(FIF.HISTORY)
        self.btn_hist.setToolTip(_T("Історія відправленого (↑/↓ у полі)"))
        self.btn_hist.clicked.connect(self._history_menu)
        row.addWidget(self.btn_hist)
        self.btn_star = ToolButton(FIF.ADD)
        self.btn_star.setToolTip(_T("Зберегти поточні дані як кнопку-макрос"))
        self.btn_star.clicked.connect(self._save_as_macro)
        row.addWidget(self.btn_star)
        self.send_mode = ComboBox()
        self.send_mode.addItem(_T("Текст"), userData="text")
        self.send_mode.addItem("HEX", userData="hex")
        self.send_mode.setToolTip(
            _T("Текст: підтримує \\n \\r \\t \\xNN.  HEX: «AA 55 01» або «AA5501»")
        )
        self.send_mode.currentIndexChanged.connect(
            lambda _: self._update_send_preview()
        )
        row.addWidget(self.send_mode)
        self.eol_combo = ComboBox()
        self.eol_combo.addItems(list(LINE_ENDINGS))
        self.eol_combo.setCurrentText(
            LINE_ENDING_KEYS.get(settings.get("serial_line_ending"), "LF (\\n)")
        )
        self.eol_combo.currentTextChanged.connect(
            lambda t: settings.put(
                serial_line_ending={v: k for k, v in LINE_ENDING_KEYS.items()}.get(
                    t, "LF"
                )
            )
        )
        row.addWidget(self.eol_combo)
        self.send_crc = ComboBox()
        self.send_crc.addItem(_T("без CRC"), userData=None)
        for name in (
            "CRC-8",
            "CRC-8/MAXIM (Dallas 1-Wire)",
            "CRC-16/MODBUS",
            "CRC-16/CCITT-FALSE (IBM-3740)",
            "CRC-16/XMODEM",
            "CRC-16/KERMIT (CCITT-TRUE)",
            "CRC-32 (ISO-HDLC, zlib)",
        ):
            if name in crcmod.BY_NAME:
                self.send_crc.addItem("+" + name.split(" (")[0], userData=f"crc|{name}")
        for n, _w, _f, _note in crcmod.CHECKSUMS[:3]:
            self.send_crc.addItem("+" + n.split(" (")[0], userData=f"sum|{n}")
        self.send_crc.setToolTip(
            _T(
                "Дописати контрольну суму в кінець (рахується від усіх байтів до кінця рядка).\n"
                "Modbus RTU: +CRC-16/MODBUS, порядок LE"
            )
        )
        saved = settings.get("serial_send_crc")
        if saved:
            i = self.send_crc.findData(saved)
            self.send_crc.setCurrentIndex(max(0, i))
        self.send_crc.currentIndexChanged.connect(
            lambda _: (
                settings.put(serial_send_crc=self.send_crc.currentData()),
                self._update_send_preview(),
            )
        )
        row.addWidget(self.send_crc)
        self.send_crc_order = ComboBox()
        self.send_crc_order.addItem("LE", userData="little")
        self.send_crc_order.addItem("BE", userData="big")
        self.send_crc_order.setToolTip(
            _T("Порядок байтів CRC: LE — молодший першим, BE — старший першим")
        )
        self.send_crc_order.setCurrentIndex(
            1 if settings.get("serial_send_crc_be") else 0
        )
        self.send_crc_order.currentIndexChanged.connect(
            lambda i: (
                settings.put(serial_send_crc_be=bool(i)),
                self._update_send_preview(),
            )
        )
        row.addWidget(self.send_crc_order)
        self.send_crc_order.setVisible(bool(self.send_crc.currentData()))
        self.send_crc.currentIndexChanged.connect(
            lambda _: self.send_crc_order.setVisible(bool(self.send_crc.currentData()))
        )
        self.btn_send = PrimaryPushButton(_T("Надіслати"))
        self.btn_send.clicked.connect(self.send_current)
        row.addWidget(self.btn_send)
        self.chk_repeat = CheckBox(_T("Кожні"))
        self.chk_repeat.toggled.connect(self._toggle_repeat)
        row.addWidget(self.chk_repeat)
        self.repeat_ms = SpinBox()
        self.repeat_ms.setRange(10, 3_600_000)
        self.repeat_ms.setValue(1000)
        self.repeat_ms.setSuffix(_T(" мс"))
        self.repeat_ms.setMaximumWidth(130)
        self.repeat_ms.valueChanged.connect(lambda v: self._repeat_timer.setInterval(v))
        row.addWidget(self.repeat_ms)
        b_file = TransparentPushButton(FIF.DOCUMENT, _T("Файл"))
        b_file.setToolTip(_T("Надіслати вміст файлу як є (сирі байти)"))
        b_file.clicked.connect(self._send_file)
        row.addWidget(b_file)
        card.body.addLayout(row)
        self.send_preview = set_secondary(CaptionLabel(""))
        self.send_preview.setFont(mono_font(9))
        self.send_preview.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        card.body.addWidget(self.send_preview)
        self.macro_row = QHBoxLayout()
        self.macro_row.setSpacing(6)
        card.body.addLayout(self.macro_row)
        self._rebuild_macros()
        self._update_send_preview()
        return card

    def _append_crc(self, payload):
        spec = self.send_crc.currentData()
        if not spec or not payload:
            return payload
        kind, name = spec.split("|", 1)
        if kind == "crc":
            s = crcmod.BY_NAME[name]
            width, val = s.width, crcmod.crc_compute(s, payload)
        else:
            _n, width, fn, _ = next(c for c in crcmod.CHECKSUMS if c[0] == name)
            val = fn(payload)
        return payload + crcmod.value_bytes(
            val, width, self.send_crc_order.currentData() == "little"
        )

    def _update_send_preview(self):
        if not hasattr(self, "send_preview"):
            return
        text = self.send_edit.text()
        if not text:
            self.send_preview.setText(
                _T(
                    "Enter — надіслати · ПКМ на пакеті / виділенні в терміналі — надіслати знову або "
                    "скопіювати байти"
                )
            )
            return
        try:
            data = self._append_crc(
                self._payload_from_input(text, self.send_mode.currentData() == "hex")
            )
        except ValueError as e:
            self.send_preview.setText(
                f"<span style='color:{kind_color('err')}'>⚠ HEX: {e}</span>"
            )
            return
        hx = data[:48].hex(" ").upper() + (" …" if len(data) > 48 else "")
        self.send_preview.setText(_TF("→ {0} байт: {1}", len(data), hx))

    def _history_menu(self):
        m = QMenu(self)
        hist = [h for h in reversed(self.send_edit.history) if h][:25]
        if not hist:
            m.addAction(_T("історія порожня")).setEnabled(False)
        for h in hist:
            m.addAction(
                h[:80],
                lambda h=h: (self.send_edit.setText(h), self.send_edit.setFocus()),
            )
        if hist:
            m.addSeparator()
            m.addAction(
                _T("🧹 Очистити історію"),
                lambda: (
                    setattr(self.send_edit, "history", []),
                    settings.put(serial_history=[]),
                ),
            )
        m.exec(self.btn_hist.mapToGlobal(self.btn_hist.rect().bottomLeft()))

    def _save_as_macro(self):
        text = self.send_edit.text().strip()
        if not text:
            QMessageBox.information(
                self, _T("Макрос"), _T("Спочатку введіть дані в поле відправки.")
            )
            return
        from PyQt6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(
            self, _T("Новий макрос"), _T("Назва кнопки:"), text=text[:16]
        )
        if not ok or not name.strip():
            return
        macros = list(settings.get("serial_macros") or [])
        macros.append(
            {
                "name": name.strip(),
                "data": text,
                "hex": self.send_mode.currentData() == "hex",
            }
        )
        settings.put(serial_macros=macros)
        self._rebuild_macros()

    def _term_menu(self, pos):
        m = self.term.createStandardContextMenu()
        sel = self.term.textCursor().selectedText().replace("\u2029", "\n")
        m.addSeparator()
        if sel:
            if self.view_combo.currentData() == "hex":
                # у HEX-дампі: беремо лише HEX-колонку рядків
                import re as _re

                toks = _re.findall(
                    r"(?<![0-9A-Fa-f:.])[0-9A-F]{2}(?![0-9A-Fa-f:.])", sel
                )
                data = bytes(int(t, 16) for t in toks)
            else:
                data = sel.encode("utf-8")
            if data:
                bytefmt.fill_menu(
                    m,
                    [data],
                    send=lambda f: self._send_bytes(f, bytefmt.escape_text(f)),
                    to_input=lambda d: self.put_to_input(
                        d, hex_mode=self.view_combo.currentData() == "hex"
                    ),
                )
        else:
            m.addAction(
                _T("виділіть текст, щоб скопіювати його байти або надіслати знову")
            ).setEnabled(False)
        m.addSeparator()
        m.addAction(_T("📍 Додати мітку (Ctrl+M)"), self.add_marker)
        m.exec(self.term.viewport().mapToGlobal(pos))

    def _rebuild_macros(self):
        while self.macro_row.count():
            it = self.macro_row.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        lbl = set_secondary(CaptionLabel(_T("Макроси:")))
        self.macro_row.addWidget(lbl)
        for m in settings.get("serial_macros") or []:
            b = TransparentPushButton(m.get("name") or "?")
            b.setToolTip(("HEX: " if m.get("hex") else "") + m.get("data", ""))
            b.clicked.connect(lambda _=False, m=m: self._send_macro(m))
            self.macro_row.addWidget(b)
        edit = TransparentPushButton(FIF.EDIT, _T("Редагувати"))
        edit.clicked.connect(self._edit_macros)
        self.macro_row.addWidget(edit)
        self.macro_row.addStretch(1)

    # ============================ порти ============================
    def _on_ports(self, ports):
        current = self.current_port()
        self.port_combo.blockSignals(True)
        self.port_combo.clear()
        for p in ports:
            label = p.short()
            if p.vidpid:
                label += f"  [{p.vidpid}]"
            self.port_combo.addItem(label, userData=p.device)
        want = current or settings.get("serial_last_port")
        idx = next((i for i, p in enumerate(ports) if p.device == want), -1)
        if idx >= 0:
            self.port_combo.setCurrentIndex(idx)
        elif want:
            self.port_combo.setText(want)
        elif ports:
            self.port_combo.setCurrentIndex(0)
        self.port_combo.blockSignals(False)
        self._on_port_selected()

    def current_port(self):
        idx = self.port_combo.currentIndex()
        text = (
            self.port_combo.text().strip() if hasattr(self.port_combo, "text") else ""
        )
        if 0 <= idx < self.port_combo.count():
            data = self.port_combo.itemData(idx)
            label = (
                self.port_combo.itemText(idx)
                if hasattr(self.port_combo, "itemText")
                else ""
            )
            if data and (not text or text == label or text.startswith(str(data))):
                return data
        if not text:
            return ""
        token = text.split(" — ")[0].strip()
        for ic in FAMILY_ICON.values():
            token = token.replace(ic, "").strip()
        return token

    def _on_port_selected(self, *_):
        p = self.watcher.find(self.current_port())
        if p is None:
            self.lbl_port_info.setText("")
            return
        bits = [
            x
            for x in (
                p.manufacturer,
                p.product,
                f"S/N {p.serial_number}" if p.serial_number else "",
                p.hint,
            )
            if x
        ]
        self.lbl_port_info.setText(" · ".join(bits))
        if not self.worker:
            self.chk_dtr.setChecked(
                p.family == "rp2040"
                or (p.vid, p.pid) in ((0x0483, 0x5740), (0x16C0, 0x0483))
            )

    # ========================== з'єднання ==========================
    def toggle_connection(self):
        if self.worker:
            self._want_reconnect = None
            self._reconnect_timer.stop()
            self.disconnect_port()
        else:
            self.connect_port()

    def open_port(self, device, baud=None):
        """Відкрити порт ззовні (з головного меню / після прошивки / з конструктора)."""
        self._suspended_for = None
        if device.startswith("ssh://"):
            return self.open_ssh_port(*parse_ssh_url(device), baud=baud)
        if self.conn_mode() != "serial":
            self.mode_combo.setCurrentIndex(self.mode_combo.findData("serial"))
        if (
            self.worker
            and self.worker.port == device
            and (baud is None or str(baud) == self.baud_combo.text())
        ):
            return
        if self.worker:
            self.disconnect_port()
            if self.worker:
                self.worker.wait(1500)
        idx = next(
            (
                i
                for i in range(self.port_combo.count())
                if self.port_combo.itemData(i) == device
            ),
            -1,
        )
        if idx >= 0:
            self.port_combo.setCurrentIndex(idx)
        else:
            self.port_combo.setText(device)
        if baud:
            self.baud_combo.setText(str(baud))
        QTimer.singleShot(100, self.connect_port)

    def connect_port(self):
        mode = self.conn_mode()
        if mode in ("tcp", "tcpserver", "udp"):
            return self._connect_net(mode)
        if mode in ("sim", "replay"):
            return self._connect_virtual(mode)
        if mode == "ssh":
            return self._connect_ssh()
        port = self.current_port() if mode == "serial" else self._rfc_url()
        if not port:
            QMessageBox.warning(self, "Serial", _T("Оберіть або введіть порт."))
            return
        try:
            baud = int(self.baud_combo.text().strip())
        except ValueError:
            QMessageBox.warning(self, "Serial", _T("Некоректна швидкість (baudrate)."))
            return
        owner = self.registry.owner_of(port) if mode == "serial" else None
        if owner and owner != OWNER:
            QMessageBox.warning(
                self, "Serial", _TF("Порт {0} зараз використовує: {1}.", port, owner)
            )
            return
        stop = float(self.stop_combo.currentText())
        stop = int(stop) if stop.is_integer() else stop
        self.worker = SerialWorker(
            port,
            baud,
            int(self.bits_combo.currentText()),
            self.parity_combo.currentData(),
            stop,
            self.flow_combo.currentData(),
            dtr=self.chk_dtr.isChecked(),
            rts=self.chk_rts.isChecked(),
        )
        self.worker.data.connect(self._on_data)
        self.worker.error.connect(self._on_error)
        self.worker.opened.connect(self._on_opened)
        self.worker.closed.connect(self._on_closed)
        self.worker.lines_changed.connect(self._on_lines)
        self.btn_connect.setEnabled(False)
        self.chip_state.set(_T("Підключення…"), "warn")
        self.worker.start()

    # ---------- порт на SSH-платі ----------
    def reload_ssh_profiles(self):
        try:
            from ssh import profiles_io

            names = sorted(profiles_io.load_profiles(), key=str.lower)
        except Exception:
            names = []
        cur = self.ssh_profile_combo.currentData() or settings.get("serial_ssh_profile")
        self.ssh_profile_combo.blockSignals(True)
        self.ssh_profile_combo.clear()
        for n in names:
            self.ssh_profile_combo.addItem(n, userData=n)
        if not names:
            self.ssh_profile_combo.addItem(
                _T("(немає профілів — створіть у SSH & SFTP)"), userData=None
            )
        self.ssh_profile_combo.setCurrentIndex(
            max(0, self.ssh_profile_combo.findData(cur))
        )
        self.ssh_profile_combo.blockSignals(False)
        if not self.ssh_port_combo.text().strip():
            self.ssh_port_combo.setText(settings.get("serial_ssh_port") or "")

    def _on_ssh_profile(self, *_):
        self.ssh_port_combo.clear()
        self._ssh_ports = {}
        if self.ssh_profile_combo.currentData() == settings.get("serial_ssh_profile"):
            self.ssh_port_combo.setText(settings.get("serial_ssh_port") or "")

    def refresh_ssh_ports(self):
        prof = self.ssh_profile_combo.currentData()
        if not prof or (self._ssh_lister and self._ssh_lister.isRunning()):
            return
        self.btn_ssh_refresh.setEnabled(False)
        self.lbl_port_info.setText(_TF("⏳ Шукаю порти на {0}…", prof))
        self._ssh_lister = RemotePortLister(prof)
        self._ssh_lister.done.connect(self._on_ssh_ports)
        self._ssh_lister.failed.connect(self._on_ssh_ports_failed)
        self._ssh_lister.finished.connect(lambda: self.btn_ssh_refresh.setEnabled(True))
        self._ssh_lister.start()

    def _on_ssh_ports(self, info):
        ports = info.get("ports") or []
        cur = self.ssh_port_combo.text().strip()
        self.ssh_port_combo.clear()
        self._ssh_ports = {}
        for p in ports:
            self.ssh_port_combo.addItem(describe_port(p), userData=p["device"])
            self._ssh_ports[p["device"]] = p
        for alias, real in (info.get("aliases") or {}).items():
            self.ssh_port_combo.addItem(f"🔌 {alias} → {real}", userData=alias)
        idx = next(
            (
                i
                for i in range(self.ssh_port_combo.count())
                if self.ssh_port_combo.itemData(i) == cur
            ),
            -1,
        )
        if idx >= 0:
            self.ssh_port_combo.setCurrentIndex(idx)
        elif cur:
            self.ssh_port_combo.setText(cur)
        elif ports:
            self.ssh_port_combo.setCurrentIndex(0)
        host = info.get("host") or info.get("ssh_host") or ""
        bits = [
            _TF("{0}: портів {1}", host, len(ports))
            if ports
            else _TF(
                "{0}: послідовних портів не знайдено — перевірте кабель і dmesg на платі",
                host,
            )
        ]
        user = info.get("user") or ""
        if ports and "dialout" not in (info.get("groups") or []) and user != "root":
            bits.append(
                _TF("⚠ {0} не в групі dialout: sudo usermod -aG dialout {0}", user)
            )
        self.lbl_port_info.setText(" · ".join(bits))

    def _on_ssh_ports_failed(self, text):
        self.lbl_port_info.setText("")
        QMessageBox.warning(self, _T("Порти на платі"), text)

    def current_ssh_port(self):
        idx = self.ssh_port_combo.currentIndex()
        text = self.ssh_port_combo.text().strip()
        if 0 <= idx < self.ssh_port_combo.count():
            data = self.ssh_port_combo.itemData(idx)
            if data and (
                not text
                or text == self.ssh_port_combo.itemText(idx)
                or text.startswith(str(data))
            ):
                return data
        token = text.split(" — ")[0].split(" → ")[0].strip()
        return token.lstrip("⚡🔷♾️🍓🔌 ").strip()

    def show_ssh_board(self, profile):
        """Перейти в режим «порт плати по SSH» для профілю і знайти порти (без підключення)."""
        if self.worker and not isinstance(self.worker, SshSerialWorker):
            self._sys(
                _T("Спочатку відключіться від поточного порту, щоб вибрати порт плати"),
                "warn",
            )
            return
        if self.worker:
            return
        self.mode_combo.setCurrentIndex(self.mode_combo.findData("ssh"))
        self.reload_ssh_profiles()
        i = self.ssh_profile_combo.findData(profile)
        if i >= 0:
            self.ssh_profile_combo.setCurrentIndex(i)
        self.refresh_ssh_ports()

    def open_ssh_port(self, profile, device, baud=None):
        """Відкрити порт плати по SSH ззовні (з розділу SSH: «Serial-монітор цього порту»)."""
        if self.worker:
            self.disconnect_port()
            if self.worker:
                self.worker.wait(1500)
        self.mode_combo.setCurrentIndex(self.mode_combo.findData("ssh"))
        self.reload_ssh_profiles()
        self.ssh_profile_combo.setCurrentIndex(
            max(0, self.ssh_profile_combo.findData(profile))
        )
        self.ssh_port_combo.setText(device)
        if baud:
            self.baud_combo.setText(str(baud))
        QTimer.singleShot(100, self.connect_port)

    def _connect_ssh(self):
        prof = self.ssh_profile_combo.currentData()
        dev = self.current_ssh_port()
        if not prof:
            QMessageBox.warning(
                self,
                "SSH",
                _T("Спочатку створіть SSH-профіль плати в розділі SSH & SFTP."),
            )
            return
        if not dev:
            QMessageBox.warning(
                self, "SSH", _T("Вкажіть порт на платі (кнопка ⟳ знайде всі).")
            )
            return
        try:
            baud = int(self.baud_combo.text().strip())
        except ValueError:
            QMessageBox.warning(self, "Serial", _T("Некоректна швидкість (baudrate)."))
            return
        stop = float(self.stop_combo.currentText())
        stop = int(stop) if stop.is_integer() else stop
        self.worker = SshSerialWorker(
            prof,
            dev,
            baud,
            int(self.bits_combo.currentText()),
            self.parity_combo.currentData(),
            stop,
            self.flow_combo.currentData(),
            dtr=self.chk_dtr.isChecked(),
            rts=self.chk_rts.isChecked(),
        )
        self.worker.data.connect(self._on_data)
        self.worker.error.connect(self._on_error)
        self.worker.opened.connect(self._on_opened)
        self.worker.closed.connect(self._on_closed)
        self.worker.lines_changed.connect(self._on_lines)
        self.btn_connect.setEnabled(False)
        self.chip_state.set(_TF("SSH: {0}…", prof), "warn")
        self.worker.start()

    def _rfc_url(self):
        host = self.host_edit.text().strip()
        if not host or not self.rport_spin.value():
            QMessageBox.warning(
                self,
                "RFC2217",
                _T(
                    "Вкажіть адресу і порт (ser2net telnet: зазвичай 2000+, ESP-Link: 23)."
                ),
            )
            return ""
        return f"rfc2217://{host}:{self.rport_spin.value()}"

    def _connect_net(self, mode):
        host = self.host_edit.text().strip()
        if mode == "tcp" and (not host or not self.rport_spin.value()):
            QMessageBox.warning(
                self, "TCP", _T("Вкажіть IP-адресу (або ім'я) і порт пристрою.")
            )
            return
        if mode == "udp" and host and not self.rport_spin.value():
            host = ""
        self.worker = NetWorker(
            mode, host, self.rport_spin.value(), self.lport_spin.value()
        )
        self.worker.data.connect(self._on_data)
        self.worker.error.connect(self._on_error)
        self.worker.opened.connect(self._on_opened)
        self.worker.closed.connect(self._on_closed)
        self.worker.note.connect(
            lambda t: (
                self._sys(t),
                self.chip_state.set(self.worker.describe(), "ok")
                if self.worker
                else None,
            )
        )
        self.btn_connect.setEnabled(False)
        self.chip_state.set(_T("Підключення…"), "warn")
        self.worker.start()

    # ---------- симулятор / відтворення ----------
    def reload_scenarios(self, select=None):
        cur = select or self.sim_combo.currentData() or settings.get("serial_sim_last")
        self.sim_combo.blockSignals(True)
        self.sim_combo.clear()
        for sc in settings.get("serial_sim_scenarios") or []:
            self.sim_combo.addItem(sc["name"], userData=sc["id"])
        if self.sim_combo.count() == 0:
            self.sim_combo.addItem(
                _T("(немає — створіть у «Сценарії…»)"), userData=None
            )
        i = self.sim_combo.findData(cur)
        self.sim_combo.setCurrentIndex(max(0, i))
        self.sim_combo.blockSignals(False)

    def start_simulation(self, scenario_id):
        """Запустити сценарій у моніторі (зі сторінки симулятора)."""
        if self.worker:
            self.disconnect_port()
            self.worker.wait(1500) if self.worker else None
        self.mode_combo.setCurrentIndex(self.mode_combo.findData("sim"))
        self.reload_scenarios(scenario_id)
        QTimer.singleShot(150, self.connect_port)

    def open_recording(self, path):
        if self.worker:
            self.disconnect_port()
            self.worker.wait(1500) if self.worker else None
        self.mode_combo.setCurrentIndex(self.mode_combo.findData("replay"))
        self.replay_edit.setText(path)
        QTimer.singleShot(150, self.connect_port)

    def _pick_replay(self):
        p, _ = QFileDialog.getOpenFileName(
            self,
            _T("Запис сесії"),
            os.path.dirname(self.replay_edit.text()),
            _T("Записи (*.serrec *.log *.txt *.bin);;Усі (*)"),
        )
        if p:
            self.replay_edit.setText(p)

    def _replay_pause(self, on):
        if isinstance(self.worker, ReplayWorker):
            self.worker.paused = on
        self.btn_replay_pause.setIcon(FIF.PLAY if on else FIF.PAUSE)

    def _replay_progress(self, cur, dur):
        if not self.replay_slider.isSliderDown():
            self.replay_slider.setValue(int(cur / dur * 1000) if dur else 0)
        self.lbl_replay.setText(_TF("{0:.1f} / {1:.1f} с", cur, dur))

    def _connect_virtual(self, mode):
        if mode == "sim":
            sid = self.sim_combo.currentData()
            sc = next(
                (
                    s
                    for s in settings.get("serial_sim_scenarios") or []
                    if s["id"] == sid
                ),
                None,
            )
            if not sc:
                QMessageBox.information(
                    self,
                    _T("Симулятор"),
                    _T("Спочатку створіть сценарій: «Сценарії…»."),
                )
                return
            settings.put(serial_sim_last=sid)
            self.worker = SimWorker(sc)
            dec = self.worker.decoder
            if dec:
                self.proto.select_protocol(dec)
        else:
            path = self.replay_edit.text().strip()
            if not os.path.isfile(path):
                QMessageBox.warning(self, _T("Відтворення"), _T("Оберіть файл запису."))
                return
            rec = [p for p in (settings.get("serial_replay_recent") or []) if p != path]
            settings.put(serial_replay_file=path, serial_replay_recent=[path] + rec[:9])
            self.worker = ReplayWorker(
                path,
                self.replay_speed.currentData(),
                self.chk_replay_loop.isChecked(),
                self.chk_replay_tx.isChecked(),
            )
            self.worker.progress.connect(self._replay_progress)
            self.worker.timebase.connect(REPLAY.add)
            self.btn_replay_pause.setChecked(False)
        self.proto.reset()
        self._session_t0 = None
        self.worker.data.connect(self._on_data)
        self.worker.error.connect(self._on_error)
        self.worker.opened.connect(self._on_opened)
        self.worker.closed.connect(self._on_closed)
        self.worker.note.connect(self._sys)
        self.btn_connect.setEnabled(False)
        self.worker.start()

    def disconnect_port(self):
        if self.worker:
            self.worker.stop()

    def _on_opened(self):
        w = self.worker
        virt = isinstance(w, (SimWorker, ReplayWorker))
        net = isinstance(w, NetWorker) or virt
        if (isinstance(w, NetWorker) or "rfc2217://" in w.port) and not virt:
            host = self.host_edit.text().strip()
            hosts = [
                h for h in (settings.get("serial_net_hosts") or []) if h and h != host
            ]
            if host:
                hosts.insert(0, host)
                if self.host_edit.findText(host) < 0:
                    self.host_edit.insertItem(0, host)
            settings.put(
                serial_net_host=host,
                serial_net_hosts=hosts[:15],
                serial_net_port=self.rport_spin.value(),
                serial_net_local=self.lport_spin.value(),
            )
        if isinstance(w, (SerialWorker, SshSerialWorker)):
            if isinstance(w, SshSerialWorker):
                settings.put(serial_ssh_profile=w.profile, serial_ssh_port=w.device)
            elif "://" not in w.port:
                self.registry.claim(w.port, OWNER)
                settings.put(serial_last_port=w.port)
            settings.put(
                serial_baud=int(w.params["baud"]),
                serial_databits=int(w.params["bytesize"]),
                serial_parity=w.params["parity"],
                serial_stopbits=w.params["stopbits"],
                serial_flow=w.params["flow"],
            )
        self._set_connected_ui(True)
        self.multi.set_main(_safe_name(w.port) or "main")
        if (
            settings.get("serial_rec_auto")
            and not self.is_recording()
            and not isinstance(w, ReplayWorker)
        ):
            self.start_recording()
            self._rec_auto = True
        if virt and isinstance(w, ReplayWorker) and w.meta.get("protocol"):
            self.proto.select_protocol(w.meta["protocol"])
        if net:
            extra = {
                "udp": _T(" — чекаю на дані"),
                "tcpserver": _T(" — чекаю на клієнта"),
            }.get(w.mode, "")
            self._sys(_TF("Підключено: {0}{1}", w.describe(), extra))
        else:
            self._sys(
                _TF(
                    "Підключено до {0} @ {1} {2}{3}{4}",
                    w.port,
                    w.params["baud"],
                    w.params["bytesize"],
                    w.params["parity"],
                    w.params["stopbits"],
                )
            )
        self._reconnect_timer.stop()
        self._reconnect_timer.setInterval(800)
        self._want_reconnect = None
        self.stats.on_connected(reconnect=self._lost_before)
        self._lost_before = False
        self.status_changed.emit(w.describe(), "online")

    def _on_closed(self, reason):
        w = self.worker
        port = w.port if w else ""
        params = dict(w.params) if w else {}
        if w:
            try:
                w.wait(1000)
            except Exception:
                pass
        net = isinstance(w, NetWorker) or "://" in port
        virt = isinstance(w, (SimWorker, ReplayWorker))
        if isinstance(w, ReplayWorker):
            REPLAY.end()
        if (
            getattr(self, "_rec_auto", False) and reason != "lost"
        ):  # автозапис — до кінця сесії (обрив не рахується)
            self._rec_auto = False
            self.stop_recording()
        self.worker = None
        self.multi.set_main(None)
        if self.script_panel.runner.running:
            self.script_panel.runner.stop(_T("порт закрито"))
        self.stats.on_disconnected()
        self._lost_before = reason == "lost"
        if not net:
            self.registry.release(port, OWNER)
        self._set_connected_ui(False)
        if self.chk_repeat.isChecked():
            self.chk_repeat.setChecked(False)
        tail = self.disp_text.flush()
        if tail:
            self.pending.append(("flush", b"", time.time()))
        if reason == "end":
            self._sys(_T("▶ Відтворення завершено"))
            self.status_changed.emit("", "idle")
            return
        if virt:
            self._sys(_TF("Зупинено: {0}", w.describe()))
            self.status_changed.emit("", "idle")
            return
        if reason == "lost":
            self._sys(
                _TF("З'єднання {0} втрачено", port)
                if net
                else _TF("Порт {0} зник (відключено / перезавантаження USB)", port),
                "warn",
            )
            if self.chk_autoreconnect.isChecked():
                self._want_reconnect = params
                if net:
                    self._want_reconnect["netmode"] = True
                    self._reconnect_timer.setInterval(2000)
                self._reconnect_timer.start()
                self.chip_state.set(_T("Чекаю на пристрій…"), "warn")
                self.status_changed.emit(_TF("{0}: чекаю на пристрій", port), "lost")
                return
        elif reason == "":
            if self._suspended_for:
                self._sys(
                    _TF("Порт {0} тимчасово звільнено для прошивки", port), "warn"
                )
            else:
                self._sys(_TF("Відключено від {0}", port))
        elif reason == "error" and self._want_reconnect:
            self._reconnect_timer.start()  # пристрій ще не готовий — пробуємо далі
            return
        self.status_changed.emit("", "idle")

    def _try_reconnect(self):
        if not self._want_reconnect or self.worker:
            self._reconnect_timer.stop()
            return
        if self._want_reconnect.get("netmode"):
            self._reconnect_timer.stop()
            self.connect_port()  # поля підключення не змінювались (були заблоковані)
            return
        port = self._want_reconnect["port"]
        if self.watcher.find(port) is None and not os.path.exists(port):
            return
        if self.registry.owner_of(port):
            return
        self._reconnect_timer.stop()
        self.baud_combo.setText(str(self._want_reconnect["baud"]))
        idx = next(
            (
                i
                for i in range(self.port_combo.count())
                if self.port_combo.itemData(i) == port
            ),
            -1,
        )
        if idx >= 0:
            self.port_combo.setCurrentIndex(idx)
        else:
            self.port_combo.setText(port)
        self.connect_port()

    def _on_error(self, text):
        if self.worker and not self.worker.ser:
            self.btn_connect.setEnabled(True)
            if self._want_reconnect:
                return  # ще не готовий після перепідключення — спробуємо пізніше
            QMessageBox.warning(self, "Serial", text)
        else:
            self.stats.port_errors += 1
            self._sys(text, "err")

    def _on_release_requested(self, device):
        if self.worker and self.worker.port == device:
            self._suspended_for = {"port": device, "baud": self.worker.params["baud"]}
            self._reconnect_timer.stop()
            self._want_reconnect = None
            self.worker.stop()
            self.worker.wait(2000)
            self.registry.release(device, OWNER)

    def _on_reclaim(self, device):
        if self._suspended_for and self._suspended_for["port"] == device:
            info = self._suspended_for
            self._suspended_for = None
            self._want_reconnect = {
                **info,
                "bytesize": 8,
                "parity": "N",
                "stopbits": 1,
                "flow": "none",
            }
            self._reconnect_timer.start()

    def _on_lines(self, st):
        txt = "  ".join(f"{'●' if v else '○'} {k}" for k, v in st.items())
        self.lbl_lines.setText(txt)

    def _set_connected_ui(self, on):
        self.btn_connect.setEnabled(True)
        self.btn_connect.setText(_T("Відключити") if on else _T("Підключити"))
        for wdg in (
            self.port_combo,
            self.baud_combo,
            self.bits_combo,
            self.parity_combo,
            self.stop_combo,
            self.flow_combo,
            self.btn_refresh,
            self.mode_combo,
            self.ssh_profile_combo,
            self.ssh_port_combo,
            self.btn_ssh_refresh,
            self.host_edit,
            self.rport_spin,
            self.lport_spin,
            self.sim_combo,
            self.replay_edit,
            self.btn_replay_pick,
            self.replay_speed,
            self.chk_replay_loop,
            self.chk_replay_tx,
        ):
            wdg.setEnabled(not on)
        self.btn_send.setEnabled(on)
        self.btn_reset.setEnabled(on)
        if on:
            self.chip_state.set(self.worker.describe(), "ok")
        else:
            self.chip_state.set(_T("Відключено"), "neutral")
            self.lbl_lines.setText("")
        self._update_term_empty()

    def _reset(self, style):
        if self.worker:
            self.worker.pulse_reset(style)
            self._sys(f"Reset ({'ESP' if style == 'esp' else 'Arduino'})")
            self.chk_rts.blockSignals(True)
            self.chk_rts.setChecked(False)
            self.chk_rts.blockSignals(False)
            if style == "esp":
                self.chk_dtr.blockSignals(True)
                self.chk_dtr.setChecked(False)
                self.chk_dtr.blockSignals(False)

    def _send_break(self):
        if self.worker:
            self.worker.send_break()
            self._sys("BREAK")

    # =========================== дані ===========================
    def _on_data(self, data, ts):
        if self._session_t0 is None:
            self._session_t0 = ts
        self._last_rx_ts = ts
        if self.triggers.rules:
            self.triggers.on_data(ts)
        if self._rec:
            self._rec.add("rx", data, ts)
        self.pending.append(("rx", data, ts))
        self._rx_total += len(data)
        self.stats.on_rx(data, ts)

    def _sys(self, text, kind="sys"):
        hints.check(text)
        self.pending.append(("sys", text.encode("utf-8"), time.time(), kind))

    def _store(self, item):
        self.raw.append(item)
        self.raw_size += len(item[1])
        while self.raw_size > RAW_CAP and self.raw:
            old = self.raw.popleft()
            self.raw_size -= len(old[1])

    def _flush(self):
        now = time.time()
        self.crash.idle(now)
        fr = self.frames.idle(now)
        if fr:
            self._add_packet(*fr)
        if not self.pending:
            self._commit_packets()
            return
        items, self.pending = self.pending, []
        lines_out = []
        for it in items:
            kind = it[0]
            if kind == "flush":
                t = self.disp_text.flush()
                if t:
                    lines_out.append((t[0], t[1], "rx"))
                lt = self.line_text.flush()
                if lt:
                    self._on_complete_line(*lt)
                continue
            self._store(it)
            if kind == "rx":
                for ts, line in self.line_text.feed(it[1], it[2]):
                    self._on_complete_line(ts, line)
                for fr in self.frames.feed(it[1], it[2]):
                    self._add_packet(*fr)
                self.proto.capture(it[1])
                if self.proto.dec is not None:
                    self.proto.feed(it[1], it[2])
                if self._blog:
                    self._blog.write(it[1])
            elif kind == "tx" and self._tlog:
                self._tlog.line(
                    it[2], it[1].decode("utf-8", "replace").rstrip(), tx=True
                )
            if not self.paused:
                lines_out.extend(self._render_item(it))
        if not self.paused:
            self._emit_lines(lines_out)
        self._commit_packets()
        if self._plot_dirty and self.tabs.currentIndex() == 1:
            self._plot_dirty = False
            self.plot.update()

    def _on_complete_line(self, ts, line):
        self._lines_total += 1
        hints.check(line)
        clean_line = strip_ansi(line)
        if self.triggers.rules:
            lvl = classify(clean_line)
            needs_pairs = any(r.get("cond") == "field" for r in self.triggers.rules)
            self.triggers.on_line(
                ts, clean_line, lvl, parse_line(clean_line) if needs_pairs else None
            )
        if self.script_panel.runner.running:
            self.script_panel.feed_line(ts, clean_line)
        self.multi.feed_main(ts, clean_line)
        for fn in self.line_listeners:
            try:
                fn(ts, clean_line)
            except Exception:  # noqa: BLE001 — слухач не має ламати монітор
                pass
        self.stats.on_line(len(line), ts, classify(line))
        self.crash.feed_line(ts, strip_ansi(line))
        if self._tlog:
            self._tlog.line(ts, strip_ansi(line))
        if self.crash.detector.cur is not None:
            return  # дамп регістрів падіння — не дані для графіка
        if self.proto.dec is not None and not self.proto.dec.text_based:
            return  # бінарний протокол: «рядки» — сміття; поля на графік — через «Повідомлення»
        if self.plot.paused:
            return
        pf = self.plot_filter.text().strip()
        clean = strip_ansi(line)
        if pf:
            if pf.startswith("re:"):
                try:
                    if not re.search(pf[3:], clean):
                        return
                except re.error:
                    return
            elif pf.lower() not in clean.lower():
                return
        pairs = parse_line(clean)
        if self.chk_named.isChecked():
            pairs = [p for p in pairs if not p[0].isdigit()]
        if pairs:
            self.plot.add_samples(pairs)
            self._plot_dirty = True

    def _render_item(self, it):
        """→ list[(ts, text, kind)] для дисплея (лише завершені рядки)."""
        kind = it[0]
        if kind == "sys":
            return [
                (
                    it[2],
                    "── " + it[1].decode("utf-8") + " ──",
                    it[3] if len(it) > 3 else "sys",
                )
            ]
        if kind == "dec":  # розшифровка падіння — звичайні рядки, без рамок
            return [(it[2], ln, it[3]) for ln in it[1].decode("utf-8").splitlines()]
        hexmode = self.view_combo.currentData() == "hex"
        if kind == "tx":
            if not self.chk_echo.isChecked():
                return []
            if hexmode:
                return self.disp_hex.feed(it[1], it[2], "tx")
            out = []
            t = self.disp_text.flush()
            if t:
                out.append((t[0], t[1], "rx"))
            shown = (
                it[3]
                if len(it) > 3
                else it[1].decode("utf-8", "replace").rstrip("\r\n")
            )
            out.append((it[2], "→ " + shown, "tx"))
            return out
        if hexmode:
            return self.disp_hex.feed(it[1], it[2], "rx")
        return [(ts, line, "rx") for ts, line in self.disp_text.feed(it[1], it[2])]

    def _filter_ok(self, text):
        f = self.filter_edit.text().strip()
        if not f:
            return True
        if f.startswith("re:"):
            try:
                return re.search(f[3:], text, re.IGNORECASE) is not None
            except re.error:
                return True
        return f.lower() in text.lower()

    def _emit_lines(self, lines):
        hexmode = self.view_combo.currentData() == "hex"
        tail = self.disp_hex.tail() if hexmode else self.disp_text.tail()
        if not lines and not self._tail_active and not tail:
            return
        if self.term_stack.currentIndex() == 0:
            self.term_stack.setCurrentIndex(1)
        cur = QTextCursor(self.term.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.beginEditBlock()
        if self._tail_active:
            cur.movePosition(
                QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor
            )
            cur.removeSelectedText()
            self._tail_active = False
            self._need_block = False
        show_ts = self.ts_combo.currentData() or "off"
        if show_ts == "off":
            show_ts = None
        hl = self.chk_hl.isChecked()
        for item in lines:
            ts, text, kind = item[0], item[1], item[2]
            if kind == "rx" and not hexmode:
                k = classify(text) if hl else "rx"
                text = strip_ansi(text)
                if not self._filter_ok(text):
                    continue
                kind = k
            self._insert_line(cur, ts, text, kind, show_ts)
            self._need_block = True
        if tail and tail[1]:
            ttext = tail[1]
            kind = tail[2] if hexmode else "rx"
            if not hexmode:
                ttext = strip_ansi(ttext)
            if hexmode or self._filter_ok(ttext):
                self._insert_line(cur, tail[0], ttext, kind, show_ts)
                self._tail_active = True
        cur.endEditBlock()
        if self.chk_autoscroll.isChecked():
            sb = self.term.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _insert_line(self, cur, ts, text, kind, show_ts):
        if self._need_block:
            cur.insertBlock()
        if show_ts and ts:
            f = QTextCharFormat()
            f.setForeground(QColor(kind_color("dim")))
            cur.insertText(
                timefmt.fmt(ts, show_ts, self._prev_line_ts, self._session_t0) + "  ", f
            )
            self._prev_line_ts = ts
        f = QTextCharFormat()
        col = kind_color(kind)
        if col:
            f.setForeground(QColor(col))
        cur.insertText(text, f)
        st = BLOCK_STATE.get(kind)
        if kind in ("warn", "sys") and text.startswith(("── 📍", "── ⚡")):
            st = STATE_MARK
        if st:
            cur.block().setUserState(st)
        if ts:
            cur.block().setUserData(TsData(ts))

    def _rerender(self):
        self.disp_text.reset()
        self.disp_hex.reset()
        self.disp_hex.gap = self.gap_spin.value() / 1000.0
        self.term.clear()
        self._need_block = False
        self._tail_active = False
        self._prev_line_ts = None
        lines = []
        for it in self.raw:
            lines.extend(self._render_item(it))
        self._emit_lines(self._visible_tail(lines))
        self._highlight_search()

    def _visible_tail(self, lines):
        """Лише останні рядки, що влізуть у термінал (ліміт блоків) — решту QPlainTextEdit однаково викине,
        а вставка — найдорожча частина перемальовки."""
        cap = self.term.maximumBlockCount() or 0
        if not cap or len(lines) <= cap:
            return lines
        hexmode = self.view_combo.currentData() == "hex"
        if not self.filter_edit.text().strip() or hexmode:
            return lines[-cap:]
        out = []
        for item in reversed(lines):
            if item[2] != "rx" or self._filter_ok(strip_ansi(item[1])):
                out.append(item)
                if len(out) >= cap:
                    break
        out.reverse()
        return out

    def _render_settings(self):
        return (is_dark(), settings.get("accent"), settings.get("serial_max_lines"))

    def _on_settings_changed(self):
        key = self._render_settings()
        if key != self._render_key:
            self._render_key = key
            mx = int(settings.get("serial_max_lines") or 20000)
            if self.term.maximumBlockCount() != mx:
                self.term.setMaximumBlockCount(mx)
            self._rerender()
        if theme_changed(self):
            self._update_rec_button()
            self._update_status_colors()

    def clear_terminal(self):
        self.raw.clear()
        self.raw_size = 0
        self._rerender()
        self._update_term_empty()

    def eventFilter(self, obj, event):
        if obj is self.btn_connect and event.type() == QEvent.Type.EnabledChange:
            self.term_empty.button.setEnabled(obj.isEnabled())
        return super().eventFilter(obj, event)

    def _update_term_empty(self):
        """Порожній стан замість термінала: нічого не підключено і в буфері немає даних."""
        empty = self.worker is None and not self.raw
        self.term_stack.setCurrentIndex(0 if empty else 1)

    def _toggle_pause(self, on):
        self.paused = on
        self.btn_pause.setText(_T("Продовжити") if on else _T("Пауза"))
        self.btn_pause.setIcon(FIF.PLAY if on else FIF.PAUSE)
        if not on:
            self._rerender()

    # ============================ пошук ============================
    def _highlight_search(self, *_):
        q = self.search_edit.text()
        sels = []
        if q:
            doc = self.term.document()
            cur = QTextCursor(doc)
            fmt = QTextCharFormat()
            fmt.setBackground(QColor(color("accent")))
            fmt.setForeground(QColor(color("on_accent")))
            while len(sels) < 2000:
                cur = doc.find(q, cur)
                if cur.isNull():
                    break
                s = QTextEdit.ExtraSelection()
                s.cursor = cur
                s.format = fmt
                sels.append(s)
        self.term.setExtraSelections(sels)

    def _find(self, backward):
        q = self.search_edit.text()
        if not q:
            return
        from PyQt6.QtGui import QTextDocument

        flags = (
            QTextDocument.FindFlag.FindBackward
            if backward
            else QTextDocument.FindFlag(0)
        )
        if not self.term.find(q, flags):
            cur = self.term.textCursor()
            cur.movePosition(
                QTextCursor.MoveOperation.End
                if backward
                else QTextCursor.MoveOperation.Start
            )
            self.term.setTextCursor(cur)
            self.term.find(q, flags)
        self.chk_autoscroll.setChecked(False)

    # ============================ відправка ============================
    def _payload_from_input(self, text, is_hex):
        if is_hex:
            return parse_hex_bytes(text)
        return escape_text_to_bytes(text) + LINE_ENDINGS.get(
            self.eol_combo.currentText(), b""
        )

    def send_current(self):
        text = self.send_edit.text()
        is_hex = self.send_mode.currentData() == "hex"
        try:
            payload = self._payload_from_input(text, is_hex)
        except ValueError as e:
            self.chk_repeat.setChecked(False)
            QMessageBox.warning(self, "HEX", _TF("Некоректні HEX-дані: {0}", e))
            return
        if not payload:
            return
        payload = self._append_crc(payload)
        shown = text if not is_hex else "HEX " + " ".join(f"{b:02X}" for b in payload)
        if self.send_crc.currentData() and not is_hex:
            shown += "  +" + self.send_crc.currentText().lstrip("+")
        if self._send_bytes(payload, shown) and not self._repeat_timer.isActive():
            self.send_edit.add_to_history(text)
            settings.put(serial_history=self.send_edit.history[-200:])
            self.send_edit.clear()

    def _send_bytes(self, payload, shown=None):
        if not self.worker or not self.worker.ser:
            self.chk_repeat.setChecked(False)
            return False
        try:
            self.worker.write(payload)
        except Exception as e:
            self._sys(_TF("Помилка відправки: {0}", e), "err")
            return False
        self._tx_total += len(payload)
        self.stats.on_tx(len(payload), time.time())
        if self._rec:
            self._rec.add("tx", payload, time.time())
        item = (
            ("tx", payload, time.time())
            if shown is None
            else ("tx", payload, time.time(), shown)
        )
        self.pending.append(item)
        return True

    def _send_macro(self, m):
        try:
            if m.get("hex"):
                payload = parse_hex_bytes(m.get("data", ""))
            else:
                payload = escape_text_to_bytes(m.get("data", "")) + LINE_ENDINGS.get(
                    self.eol_combo.currentText(), b""
                )
        except ValueError as e:
            QMessageBox.warning(self, _T("Макрос"), _TF("Некоректні HEX-дані: {0}", e))
            return
        self._send_bytes(
            payload,
            ("HEX " + " ".join(f"{b:02X}" for b in payload))
            if m.get("hex")
            else m.get("data"),
        )

    def _edit_macros(self):
        dlg = MacroDialog(settings.get("serial_macros") or [], self)
        if dlg.exec():
            settings.put(serial_macros=dlg.macros())
            self._rebuild_macros()

    def _toggle_repeat(self, on):
        if on:
            if not self.worker:
                self.chk_repeat.setChecked(False)
                return
            self._repeat_timer.setInterval(self.repeat_ms.value())
            self._repeat_timer.start()
        else:
            self._repeat_timer.stop()

    def _send_file(self):
        if not self.worker:
            QMessageBox.information(
                self, "Serial", _T("Спочатку підключіться до порту.")
            )
            return
        path, _ = QFileDialog.getOpenFileName(self, _T("Надіслати файл"))
        if not path:
            return
        with open(path, "rb") as f:
            data = f.read()
        if (
            len(data) > 4 * 1024 * 1024
            and QMessageBox.question(
                self, _T("Файл"), _TF("Файл {0}. Надіслати?", human_size(len(data)))
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self._send_bytes(
            data, _TF("[файл {0}, {1}]", os.path.basename(path), human_size(len(data)))
        ):
            self._sys(
                _TF("Надіслано {0} байт з {1}", len(data), os.path.basename(path))
            )

    # ============================ графік ============================
    def _on_series_added(self, name):
        it = QListWidgetItem(f"■ {name}")
        it.setData(Qt.ItemDataRole.UserRole, name)
        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        it.setCheckState(Qt.CheckState.Checked)
        it.setForeground(QColor(self.plot.series[name].color))
        self.series_list.addItem(it)

    def _clear_plot(self):
        self.plot.clear()
        self.series_list.clear()
        self.stats_label.setText("")

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(
            self, _T("Експорт CSV"), "serial_plot.csv", "CSV (*.csv)"
        )
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.plot.to_csv())

    def _export_png(self):
        path, _ = QFileDialog.getSaveFileName(
            self, _T("Зберегти графік"), "serial_plot.png", "PNG (*.png)"
        )
        if path:
            self.plot.grab().save(path)

    # ============================ пакети ============================
    def _apply_frame_cfg(self):
        self.frames.gap = self.gap_spin.value() / 1000.0
        self.disp_hex.gap = self.frames.gap
        settings.put(serial_frame_gap_ms=self.gap_spin.value())
        try:
            self.frames.delim = (
                parse_hex_bytes(self.delim_edit.text())
                if self.delim_edit.text().strip()
                else b""
            )
            self.delim_edit.setError(False)
        except ValueError:
            self.frames.delim = b""
            self.delim_edit.setError(True)

    def _crc_check(self, frame):
        spec = self.pk_crc.currentData()
        if not spec:
            return None, ""
        kind, name = spec
        if kind == "crc":
            s = crcmod.BY_NAME[name]
            width, fn = s.width, (lambda d, s=s: crcmod.crc_compute(s, d))
        else:
            n, width, fn, _ = next(c for c in crcmod.CHECKSUMS if c[0] == name)
        nbytes = (width + 7) // 8
        skip, after = self.pk_skip.value(), self.pk_tail.value()
        end = len(frame) - after
        if end - nbytes <= skip:
            return False, _T("коротко")
        body = frame[skip : end - nbytes]
        got = int.from_bytes(frame[end - nbytes : end], self.pk_order.currentData())
        calc = fn(body)
        ok = calc == got
        return ok, ("✅ " if ok else "❌ ") + crcmod.fmt_value(calc, width) + (
            "" if ok else f" ≠ {crcmod.fmt_value(got, width)}"
        )

    def _add_packet(self, ts, frame):
        """Пакет іде в модель пачкою; на екран — при наступному _flush (один раз на оновлення)."""
        self.pk_model.add(ts, frame)
        p = self.pk_model._pending[-1]
        self.stats.on_frame(p.ok)
        if p.ok is False and self.triggers.rules:
            self.triggers.on_crc_error(ts, bytes(frame[:32]).hex(" ").upper())

    def _commit_packets(self):
        if self.pk_model.commit():
            visible = self.tabs.currentIndex() == self.tabs.indexOf(self._pk_tab)
            if visible and self.chk_autoscroll.isChecked():
                self.pk_table.scrollToBottom()
            self._pk_summary()

    def _pk_summary(self):
        m = self.pk_model
        extra = (
            f"   ·   CRC: ✅ {m.crc_ok}  ❌ {m.crc_bad}"
            if self.pk_crc.currentData()
            else ""
        )
        shown = len(m.rows)
        tail = _TF("   ·   у таблиці останні {0}", shown) if shown < m.n else ""
        self.pk_summary.setText(_TF("Пакетів: {0}{1}", m.n, extra) + tail)

    def selected_packets(self):
        rows = (
            sorted({i.row() for i in self.pk_table.selectionModel().selectedRows()})
            if self.pk_table.selectionModel()
            else []
        )
        out = []
        for r in rows:
            p = self.pk_model.packet(r)
            if p:
                out.append(bytes(p.frame))
        return out

    def _packet_menu(self, pos):
        if not self.selected_packets():
            idx = self.pk_table.indexAt(pos)
            if not idx.isValid():
                return
            self.pk_table.selectRow(idx.row())
        frames = self.selected_packets()
        m = QMenu(self)
        bytefmt.fill_menu(
            m,
            frames,
            send=lambda f: self._send_bytes(f, "HEX " + f.hex(" ").upper()),
            to_input=self.put_to_input,
        )
        m.exec(self.pk_table.viewport().mapToGlobal(pos))

    def put_to_input(self, data, hex_mode=True):
        """Байти → поле відправки (HEX або текст з \\xNN) — щоб змінити й надіслати."""
        if hex_mode:
            self.send_mode.setCurrentIndex(self.send_mode.findData("hex"))
            self.send_edit.setText(data.hex(" ").upper())
        else:
            self.send_mode.setCurrentIndex(self.send_mode.findData("text"))
            self.send_edit.setText(bytefmt.escape_text(data))
        self.send_edit.setFocus()

    def _copy_packet(self, index):
        p = self.pk_model.packet(index.row())
        if p:
            copy_text(hex_text(p.frame, limit=1 << 20))

    def _rebuild_packet_table(self):
        self._recheck_packets()

    def _recheck_packets(self, *_):
        self.pk_model.checker = self._crc_check if self.pk_crc.currentData() else None
        self.pk_model.recheck()
        self._pk_summary()

    def _clear_packets(self):
        self.pk_model.clear()
        self.frame_count = 0
        self.pk_summary.setText(_T("Пакетів: 0"))

    @property
    def _packets(self):
        """Сумісність: [(ts, кадр)] пакетів у таблиці."""
        return self.pk_model.frames()

    # ============================ файли/статистика ============================
    # ---------------------------- тригери ----------------------------
    def _on_proto_msgs(self, msgs):
        if not self.triggers.rules:
            return
        for m in msgs:
            self.triggers.on_proto(m.ts, m.type, m.summary)

    def _on_trigger(self, rule, ctx):
        name = rule.get("name") or _T("Тригер")
        for act in [rule.get("action")] + list(rule.get("also") or []):
            if act == "notify":
                self.notify.emit(f"⚡ {name}", ctx[:200], "warning")
            elif act == "sound":
                beep()
            elif act == "marker":
                self._sys(f"⚡ {name}: {ctx[:120]}", "warn")
            elif act == "send":
                try:
                    data = (
                        parse_hex_bytes(rule.get("payload", ""))
                        if rule.get("hex")
                        else escape_text_to_bytes(rule.get("payload", ""))
                        + LINE_ENDINGS.get(self.eol_combo.currentText(), b"")
                    )
                except ValueError:
                    continue
                self._send_bytes(data, f"⚡ {rule.get('payload', '')}")
            elif act == "rec_start" and not self.is_recording():
                self.start_recording()
            elif act == "rec_stop" and self.is_recording():
                self.stop_recording()
            elif act == "pause" and not self.btn_pause.isChecked():
                self.btn_pause.setChecked(True)

    # ---------------------------- запис у файл ----------------------------
    def _build_rec_control(self):
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.btn_rec = PushButton(_rec_icon(False), _T("Записувати"))
        self.btn_rec.setCheckable(True)
        self.btn_rec.setMinimumWidth(150)
        self.btn_rec.setToolTip(
            _T(
                "Увімкнути / вимкнути запис у файл у будь-який момент — і до, і під час підключення.\n"
                "Кожен рядок записується з датою й часом прийому. Формат і папка — у меню ⋯"
            )
        )
        self.btn_rec.toggled.connect(self._on_rec_toggled)
        lay.addWidget(self.btn_rec)
        self.btn_rec_menu = ToolButton(FIF.MORE)
        self.btn_rec_menu.setToolTip(_T("Формат, папка, автозапис"))
        self.btn_rec_menu.clicked.connect(self._rec_menu)
        lay.addWidget(self.btn_rec_menu)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=self.btn_rec.toggle)
        return box

    def _rec_menu(self):
        m = QMenu(self)
        cur = settings.get("serial_rec_fmt") or "serrec+log"
        hdr = m.addAction(_T("Формат запису"))
        hdr.setEnabled(False)
        tips = {
            "serrec+log": _T("сесія для відтворення + текстовий журнал з часом"),
            "serrec": _T("сесія для відтворення (усі байти з точним часом)"),
            "log": _T("текстовий журнал: [дата час] рядок"),
            "bin": _T("лише сирі прийняті байти"),
        }
        for k, title in REC_FORMATS:
            a = m.addAction(
                f"{title}  —  {tips[k]}", lambda k=k: settings.put(serial_rec_fmt=k)
            )
            a.setCheckable(True)
            a.setChecked(k == cur)
            a.setEnabled(not self.is_recording())
        m.addSeparator()
        a = m.addAction(
            _T("Записувати кожне підключення автоматично"),
            lambda: settings.put(serial_rec_auto=not settings.get("serial_rec_auto")),
        )
        a.setCheckable(True)
        a.setChecked(bool(settings.get("serial_rec_auto")))
        m.addSeparator()
        m.addAction(
            _T("💾 Записувати у вибраний файл…"), self._rec_pick_file
        ).setEnabled(not self.is_recording())
        m.addAction(_TF("📁 Папка: {0}…", rec_dir()), self._rec_pick_dir)
        m.addAction(
            _T("📂 Відкрити папку із записами"), lambda: self._open_path(rec_dir())
        )
        m.addAction(
            _T("🕘 Переглянути запис (з часом прийому)…"), self._view_record
        ).setEnabled(self.worker is None)
        last = [p for p in self._rec_paths if os.path.exists(p)]
        if last:
            m.addSeparator()
            serrec = next((p for p in last if p.endswith(".serrec")), None)
            if serrec:
                m.addAction(
                    _T("▶ Відтворити останній запис"), lambda: self.replay_file(serrec)
                )
            for pth in last:
                m.addAction(
                    f"📄 {os.path.basename(pth)}", lambda pth=pth: self._open_path(pth)
                )
        m.exec(self.btn_rec_menu.mapToGlobal(self.btn_rec_menu.rect().bottomLeft()))

    def _open_path(self, path):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        os.makedirs(path, exist_ok=True) if not os.path.splitext(path)[1] else None
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _rec_pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, _T("Папка для записів"), rec_dir())
        if d:
            settings.put(serial_rec_dir=d)

    def _rec_pick_file(self):
        path, flt = QFileDialog.getSaveFileName(
            self,
            _T("Записувати потік у файл"),
            os.path.join(rec_dir(), time.strftime("serial_%Y%m%d_%H%M%S.serrec")),
            _T(
                "Сесія для відтворення (*.serrec);;Текст з часом (*.log *.txt);;Сирі байти (*.bin)"
            ),
        )
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        if not ext:
            ext = ".serrec" if "serrec" in flt else ".bin" if "bin" in flt else ".log"
            path += ext
        self.start_recording({".serrec": "serrec", ".bin": "bin"}.get(ext, "log"), path)

    def is_recording(self):
        return bool(self._rec or self._tlog or self._blog)

    def _on_rec_toggled(self, on):
        if on and not self.is_recording():
            self.start_recording()
        elif not on and self.is_recording():
            self.stop_recording()

    def start_recording(self, fmt=None, path=None):
        """Почати запис. fmt: serrec | log | bin | serrec+log; path — явний файл (інакше — авто-ім'я в папці записів)."""
        if self.is_recording():
            return
        fmt = fmt or settings.get("serial_rec_fmt") or "serrec+log"
        w = self.worker
        if path:
            base = os.path.splitext(path)[0]
        else:
            d = rec_dir()
            try:
                os.makedirs(d, exist_ok=True)
            except OSError as e:
                self._sys(_TF("Не вдалося створити папку {0}: {1}", d, e), "err")
                self._set_rec_button(False)
                return
            tag = _safe_name(w.port) if w else ""
            base = os.path.join(
                d, time.strftime("serial_%Y%m%d_%H%M%S") + (f"_{tag}" if tag else "")
            )
        paths = []
        try:
            if "serrec" in fmt:
                p = (
                    path
                    if path and path.lower().endswith(".serrec")
                    else base + ".serrec"
                )
                self._rec = SessionRecorder(
                    p,
                    {
                        "port": w.port if w else "",
                        "baud": (w.params or {}).get("baud") if w else None,
                        "protocol": self.proto.combo.currentData() or "",
                    },
                )
                paths.append(p)
            if "log" in fmt:
                p = path if path and fmt == "log" else base + ".log"
                self._tlog = TextLogger(p)
                paths.append(p)
            if fmt == "bin":
                p = path or base + ".bin"
                self._blog = BinLogger(p)
                paths.append(p)
        except OSError as e:
            self._close_loggers()
            self._sys(_TF("Не вдалося почати запис: {0}", e), "err")
            self._set_rec_button(False)
            return
        self._rec_paths = paths
        self._rec_started = time.time()
        self._set_rec_button(True)
        self._sys(_TF("⏺ Запис: {0}", " + ".join(paths)))

    def _close_loggers(self):
        for lg in (self._rec, self._tlog, self._blog):
            if lg:
                lg.close()
        self._rec = self._tlog = self._blog = None

    def rec_bytes(self):
        return sum(lg.bytes for lg in (self._rec, self._tlog, self._blog) if lg)

    def stop_recording(self):
        if not self.is_recording():
            return
        size = self.rec_bytes()
        dur = time.time() - (self._rec_started or time.time())
        self._close_loggers()
        self._rec_started = None
        self._set_rec_button(False)
        self._sys(
            _TF(
                "⏹ Запис збережено ({0}, {1}): {2}",
                fmt_dur(dur),
                human_size(size),
                " + ".join(self._rec_paths),
            )
        )
        self.notify.emit(_T("Запис збережено"), "\n".join(self._rec_paths), "success")

    def _set_rec_button(self, on):
        self.btn_rec.blockSignals(True)
        self.btn_rec.setChecked(on)
        self.btn_rec.blockSignals(False)
        self._update_rec_button()

    def _update_rec_button(self):
        recording = self.is_recording()
        # іконку й стиль міняємо лише при зміні стану запису або теми; щосекунди оновлюється тільки текст
        look = (recording, theme_signature())
        restyle = look != getattr(self, "_rec_look", None)
        self._rec_look = look
        if recording:
            dur = time.time() - (self._rec_started or time.time())
            self.btn_rec.setText(f"REC {fmt_dur(dur)} · {human_size(self.rec_bytes())}")
            if not restyle:
                return
            self.btn_rec.setIcon(_rec_icon(True))
            self.btn_rec.setStyleSheet(
                f"PushButton {{ color: {color('danger')}; background: {color('danger_soft')};"
                f" border: 1px solid {color('danger_border')}; border-radius: 6px; font-weight: 600;"
                f" padding: 5px 12px 5px 34px; }}"
                f"PushButton:hover {{ background: {rgba(color('danger'), 0.22)}; }}"
            )
            self.btn_rec.setToolTip(
                _T("Йде запис — натисніть, щоб зупинити (Ctrl+R)")
                + "\n"
                + "\n".join(self._rec_paths)
            )
        else:
            self.btn_rec.setText(_T("Записувати"))
            if not restyle:
                return
            self.btn_rec.setIcon(_rec_icon(False))
            if getattr(self, "_rec_styled", False):
                # повернути стандартний Fluent-стиль кнопки (порожній QSS прибрав би й відступ під іконку)
                FluentStyleSheet.BUTTON.apply(self.btn_rec)
            self.btn_rec.setToolTip(
                _T(
                    "Увімкнути запис у файл (Ctrl+R). Кожен рядок — з датою й часом прийому.\n"
                    "Формат і папка — у меню ⋯"
                )
            )
        self._rec_styled = recording

    def _view_record(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            _T("Переглянути запис"),
            rec_dir(),
            _T("Записи (*.serrec *.log *.txt *.bin);;Усі (*)"),
        )
        if path:
            self.replay_file(path, fast=True)

    def replay_file(self, path, fast=False):
        """Програти запис; fast — одразу весь (для перегляду історії: час кожного рядка — справжній)."""
        if self.worker:
            return
        if fast:
            self.replay_speed.setCurrentIndex(max(0, self.replay_speed.findData(0.0)))
            if self.ts_combo.currentData() == "off":
                self.ts_combo.setCurrentIndex(self.ts_combo.findData("time"))
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData("replay")))
        self.replay_edit.setText(path)
        self.toggle_connection()

    def _save_buffer(self):
        path, flt = QFileDialog.getSaveFileName(
            self,
            _T("Зберегти"),
            time.strftime("serial_%Y%m%d_%H%M%S.log"),
            _T(
                "Усі рядки з датою й часом прийому (*.log);;Видимий текст (*.txt);;Сирі RX-байти (*.bin)"
            ),
        )
        if not path:
            return
        if path.lower().endswith(".log") or (
            ".log" in flt and not path.lower().endswith((".txt", ".bin"))
        ):
            self._save_timed_log(path)
            return
        if path.lower().endswith(".bin") or "bin" in flt:
            with open(path, "wb") as f:
                for it in self.raw:
                    if it[0] == "rx":
                        f.write(it[1])
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.term.toPlainText())

    def _save_timed_log(self, path):
        """Увесь буфер (не лише видимий) — рядок за рядком з повною датою й часом прийому."""
        lines = TextLines()
        with open(path, "w", encoding="utf-8") as f:
            for it in self.raw:
                if it[0] == "rx":
                    f.writelines(
                        f"[{timefmt.full(ts)}] {strip_ansi(ln)}\n"
                        for ts, ln in lines.feed(it[1], it[2])
                    )
                elif it[0] == "tx":
                    f.write(
                        f"[{timefmt.full(it[2])}] TX: {it[1].decode('utf-8', 'replace').rstrip()}\n"
                    )
                elif it[0] in ("sys", "dec"):
                    f.writelines(
                        f"[{timefmt.full(it[2])}] -- {ln}\n"
                        for ln in it[1].decode("utf-8", "replace").splitlines()
                    )
            t = lines.flush()
            if t:
                f.write(f"[{timefmt.full(t[0])}] {strip_ansi(t[1])}\n")
        self._sys(_TF("Збережено: {0}", path))

    def _update_stats(self):
        rate = self._rx_total - self._last_rx_total
        self._last_rx_total = self._rx_total
        self._rate_rx.append(rate)
        st = self.stats
        if self.proto.dec is not None:
            st.proto_ok, st.proto_bad = self.proto.dec.ok, self.proto.dec.bad
        snap = st.snapshot()
        lv = snap["levels"]
        if self.triggers.rules:
            self.triggers.tick(time.time(), self._last_rx_ts)
        if self.tabs.currentIndex() == 0 and self.timeline.isVisible():
            self.timeline.rebuild()
        if self.is_recording():
            self._update_rec_button()
        self.sb_rx.setText(f"⬇ {human_size(snap['rx'])} · {fmt_rate(snap['rate'])}")
        self.sb_tx.setText(f"⬆ {human_size(snap['tx'])}")
        self.sb_lines.setText(_TF("≡ {0} рядків", snap["lines"]))
        e, w = lv.get("err", 0), lv.get("warn", 0)
        self.sb_err.setText(f"⛔ {e}")
        self.sb_warn.setText(f"⚠ {w}")
        self._sb_counts = (e, w)
        self._update_status_colors()
        self.sb_pk.setText(
            _TF("пакетів {0}", snap["frames"])
            + (_TF(" · CRC ✕ {0}", snap["crc_bad"]) if snap["crc_bad"] else "")
        )
        cf = snap["connected_for"]
        self.sb_time.setText(
            _TF("з'єднання {0}", fmt_dur(cf)) if cf is not None else ""
        )
        if self.tabs.currentIndex() == 1:
            self.plot.update()
            rows = []
            for s in self.plot.series.values():
                stt = s.stats()
                if stt:
                    rows.append(
                        f"<span style='color:{s.color}'>■</span> <b>{s.name}</b>: {fmt_num(stt['last'])}"
                        f"<br>&nbsp;&nbsp;min {fmt_num(stt['min'])} · max {fmt_num(stt['max'])} · avg {fmt_num(stt['avg'])}"
                    )
            self.stats_label.setText("<br>".join(rows))
        elif self.tabs.currentWidget() is self.stats_view:
            self.stats_view.refresh()

    # ============================ рядок стану ============================
    def _build_status_bar(self):
        row = QHBoxLayout()
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(14)

        def mk(tip):
            lb = set_secondary(CaptionLabel(""))
            lb.setToolTip(tip)
            return lb

        self.sb_rx = mk(_T("Отримано всього · швидкість за останні 3 с"))
        self.sb_tx = mk(_T("Надіслано всього"))
        self.sb_lines = mk(_T("Завершених рядків"))
        self.sb_pk = mk(_T("Пакетів (вкладка «Пакети») · з помилкою CRC"))
        self.sb_time = mk(_T("Тривалість поточного з'єднання"))
        self._sb_counts = (0, 0)
        self.sb_err = TransparentPushButton("⛔ 0")
        self.sb_err.setToolTip(
            _T(
                "Рядків з помилками. Клік / F8 — до наступної, Shift+F8 — до попередньої"
            )
        )
        self.sb_err.clicked.connect(lambda: self.jump_to("err"))
        self.sb_warn = TransparentPushButton("⚠ 0")
        self.sb_warn.setToolTip(_T("Рядків з попередженнями. Клік — до наступного"))
        self.sb_warn.clicked.connect(lambda: self.jump_to("warn"))
        for w in (
            self.sb_rx,
            self.sb_tx,
            self.sb_lines,
            self.sb_err,
            self.sb_warn,
            self.sb_pk,
        ):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.sb_time)
        self._update_status_colors()
        return row

    def _update_status_colors(self):
        """Лічильники помилок / попереджень: кольорові, коли не нуль, інакше приглушені (токени теми)."""
        e, w = self._sb_counts
        for btn, n, kind in ((self.sb_err, e, "danger"), (self.sb_warn, w, "warning")):
            fg = color(kind) if n else color("text_secondary")
            btn.setStyleSheet(
                f"PushButton {{ color: {fg}; background: transparent; border: none; padding: 2px 8px;"
                f" font-weight: {600 if n else 400}; border-radius: 4px; }}"
                f"PushButton:hover {{ background: {color('hover')}; }}"
            )

    def jump_to(self, kind, backward=False):
        """Перейти в терміналі до наступного (попереднього) рядка з помилкою / попередженням."""
        want = BLOCK_STATE[kind]
        if self.tabs.currentIndex() != 0:
            self.tabs.setCurrentIndex(0)
        doc = self.term.document()
        cur = self.term.textCursor()
        b = cur.block()
        b = b.previous() if backward else b.next()
        wrapped = False
        while True:
            if not b.isValid():
                if wrapped:
                    return False
                wrapped = True
                b = doc.lastBlock() if backward else doc.firstBlock()
                continue
            if b.userState() == want:
                break
            b = b.previous() if backward else b.next()
        self.chk_autoscroll.setChecked(False)
        c = QTextCursor(b)
        c.select(QTextCursor.SelectionType.LineUnderCursor)
        self.term.setTextCursor(c)
        self.term.centerCursor()
        return True

    def add_marker(self):
        """Мітка в потоці (Ctrl+M): помітити момент («натиснув кнопку», «вмикаю мотор») і потім знайти його."""
        self._markers += 1
        self.stats.markers = self._markers
        self._sys(
            _TF("📍 Мітка {0} · {1}", self._markers, time.strftime("%H:%M:%S")), "warn"
        )

    def _reset_stats(self):
        connected = self.stats.connected_at
        self.stats.reset()
        if connected:
            self.stats.connected_at = connected
            self.stats.connections = 1
        self.stats_view.refresh()

    def _on_tab(self, i):
        w = self.tabs.widget(i)
        if w is self._pk_tab and self.chk_autoscroll.isChecked():
            self.pk_table.scrollToBottom()
        elif w is self.stats_view:
            self.stats_view.refresh()

    def _on_crash_decoded(self, rep):
        n = self.notify
        n.emit(_T("💥 Плата впала"), rep.reason, "err")
        if not self.crash.chk_term.isChecked():
            return
        if not rep.frames:
            self.pending.append(
                (
                    "sys",
                    _TF("💥 {0} — див. вкладку «Збої»", rep.reason).encode("utf-8"),
                    time.time(),
                    "err",
                )
            )
            return
        lines = [
            f"💥 {rep.reason}"
            + (
                _T(" — розшифровка:")
                if rep.decoded
                else _T(" — адреси (оберіть ELF у вкладці «Збої»):")
            )
        ]
        if rep.explanation():
            lines.append("   " + rep.explanation())
        if rep.note:
            lines.append("   " + rep.note)
        lines += [
            "   " + format_frame(i, f).replace("\n", "\n   ")
            for i, f in enumerate(rep.frames[:20])
        ]
        self.pending.append(
            ("dec", "\n".join(lines).encode("utf-8"), time.time(), "err")
        )

    def _proto_plot(self, pairs):
        if not self.plot.paused and pairs:
            self.plot.add_samples(pairs)
            self._plot_dirty = True

    def _proto_send(self, data, label):
        if not self._send_bytes(data, f"[{label}]" if label else None) and label:
            self._sys(_T("Порт не відкрито — команду протоколу не надіслано"), "warn")

    def _proto_port(self, p):
        """Рекомендовані параметри порту для протоколу; якщо порт відкритий — перепідключитись."""
        self.baud_combo.setText(str(p["baud"]))
        self.bits_combo.setCurrentText(str(p.get("bits", 8)))
        self.parity_combo.setCurrentIndex(
            ["N", "E", "O", "M", "S"].index(p.get("parity", "N"))
        )
        self.stop_combo.setCurrentText(str(p.get("stop", 1)))
        self.flow_combo.setCurrentIndex(0)
        if self.worker and not isinstance(
            self.worker, (NetWorker, SimWorker, ReplayWorker)
        ):
            port = self.worker.port
            self._sys(
                _TF(
                    "Перепідключення з параметрами протоколу: {0} 8{1}{2}",
                    p["baud"],
                    p.get("parity", "N"),
                    p.get("stop", 1),
                )
            )
            self._reopen(port)

    def _reopen(self, port, tries=0):
        """Закрити порт і відкрити знову, коли потік читання завершиться."""
        if tries == 0:
            self._want_reconnect = None
            self.disconnect_port()
        if self.worker and tries < 30:
            QTimer.singleShot(100, lambda: self._reopen(port, tries + 1))
            return
        if port.startswith("ssh://"):
            self.connect_port()  # режим і поля SSH не змінились
            return
        self.open_port(port)

    def showEvent(self, e):
        super().showEvent(e)
        self.plot.update()

    def is_connected(self):
        return self.worker is not None and self.worker.ser is not None

    def shutdown(self):
        if self._rec:
            self._rec.close()
            self._rec = None
        self.proto.shutdown()
        self._reconnect_timer.stop()
        self._repeat_timer.stop()
        if self.worker:
            self.worker.stop()
            self.worker.wait(1500)
        self._close_loggers()
        self.multi.shutdown()
        self.script_panel.runner.stop()
