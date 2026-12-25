"""Розділ «Дрони»: наземна станція для MAVLink (ArduPilot / PX4), Betaflight / INAV (MSP + CLI), ELRS / CRSF,
DroneCAN через SLCAN, перегляд логів польотів, SITL і зв'язок PX4/ArduPilot з ROS 2, калькулятори."""
from core.i18n import _T, _TF
import collections
import os
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout,
                             QHBoxLayout, QHeaderView, QLabel, QMenu, QMessageBox, QProgressBar, QSplitter,
                             QTableWidget, QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                             QWidget)
from qfluentwidgets import BodyLabel, CaptionLabel, ComboBox, EditableComboBox, LineEdit, PrimaryPushButton, PushButton
from qfluentwidgets import FluentIcon as FIF
from core.ui import Card, LogView, PageHeader, StatusBadge, kind_color, mono_font, set_secondary, theme_icon
from core.theme import tok

from core.app_settings import settings
from .link import DroneLink
from .mav import MavSession, diff_params, format_param_file, mode_list, parse_param_file
from .widgets import AttitudeIndicator, Gauge, GeoMap, SeriesPlot

PROTOCOLS = [("auto", _T("Автовизначення")), ("mavlink", "MAVLink (ArduPilot / PX4)"),
             ("msp", "MSP (Betaflight / INAV)"), ("crsf", "CRSF / ELRS"), ("dronecan", "DroneCAN (SLCAN)")]
SIM_GENS = [("mavlink", _T("ArduCopter (MAVLink)")), ("msp", _T("Betaflight (MSP + CLI)")),
            ("crsf", _T("ELRS: приймач, TX-модуль, телеметрія")), ("dronecan", _T("DroneCAN-шина: GPS, ESC, батарея"))]
BAUDS = ["57600", "115200", "230400", "420000", "460800", "921600", "1000000", "2000000"]
SEV_KIND = {0: "err", 1: "err", 2: "err", 3: "err", 4: "warn", 5: "warn", 6: "rx", 7: "dim"}
SEV_NAME = {0: "EMERG", 1: "ALERT", 2: "CRIT", 3: "ERROR", 4: "WARN", 5: "NOTICE", 6: "INFO", 7: "DEBUG"}


def _f(v, fmt="{:.1f}", dash="—"):
    return dash if v is None else fmt.format(v)


class _ProtoDetect:
    """Визначає протокол за першими байтами: декодери-кандидати змагаються, хто першим розбере 3 кадри."""

    def __init__(self):
        from serial_tools.protocols.can import SlcanDecoder
        from serial_tools.protocols.fc import MspDecoder
        from serial_tools.protocols.mavlink import MavlinkDecoder
        from serial_tools.protocols.rc import CrsfDecoder
        self.dec = {"mavlink": MavlinkDecoder(), "msp": MspDecoder(), "crsf": CrsfDecoder(), "dronecan": SlcanDecoder()}
        self.hits = collections.Counter()
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        del self.buf[:-65536]
        for k, d in self.dec.items():
            try:
                for m in d.feed(data):
                    if m.ok and m.type not in ("?", "TEXT", "ERROR"):
                        if k == "dronecan" and not str(m.type).startswith("ID "):
                            continue
                        self.hits[k] += 1
            except Exception:
                pass
        best = self.hits.most_common(1)
        if best and best[0][1] >= 3:
            return best[0][0]
        return None


class DronesPage(QWidget):
    notify = pyqtSignal(str, str, str)
    open_article = pyqtSignal(str)
    open_ros2 = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.link = DroneLink()
        self.proto = None
        self._detect = None
        self._probe_n = 0
        self.forwarder = None
        self.mav = MavSession()
        from .msp import MspSession
        from .crsf import CrsfConfig
        from .dronecan import DroneCanBus
        self.msp = MspSession()
        self.crsf = CrsfConfig()
        self.can = DroneCanBus()
        for s in (self.mav, self.msp, self.crsf, self.can):
            s.send.connect(self._write)
        self.link.data.connect(self._on_data)
        self.link.opened.connect(self._on_opened)
        self.link.closed.connect(self._on_closed)
        self.link.error.connect(lambda e: (self.log_note(_TF("✗ {0}", e), "err"), self.notify.emit(_T("Дрони"), e, "err")))
        self.link.note.connect(lambda t: self.log_note(t, "dim"))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        header = PageHeader("🚁", _T("Дрони"),
                            _T("Наземна станція MAVLink (ArduPilot / PX4), Betaflight / INAV, ELRS, DroneCAN, логи "
                               "польотів, SITL, PX4 ↔ ROS 2, калькулятори — по USB, радіомодему, UDP або TCP"))
        lay.addWidget(header)
        lay.addWidget(self._conn_bar())
        header.right.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        from .tabs_fc import BetaflightTab, DroneCanTab, ElrsTab
        from .tabs_tools import CalcTab, LogsTab, SitlTab
        self.t_flight = FlightTab(self)
        self.t_map = MapTab(self)
        self.t_params = ParamsTab(self)
        self.t_insp = InspectorTab(self)
        self.t_bf = BetaflightTab(self)
        self.t_logs = LogsTab(self)
        self.t_elrs = ElrsTab(self)
        self.t_can = DroneCanTab(self)
        self.t_sitl = SitlTab(self)
        self.t_calc = CalcTab(self)
        from .tabs_flash import FlashTab
        self.t_flash = FlashTab(self)
        for w, ic, t in ((self.t_flight, FIF.AIRPLANE, _T("Політ")), (self.t_map, FIF.GLOBE, _T("Карта й місія")),
                         (self.t_params, FIF.SETTING, _T("Параметри")), (self.t_insp, FIF.SEARCH, _T("Повідомлення")),
                         (self.t_bf, FIF.DEVELOPER_TOOLS, "Betaflight / INAV"),
                         (self.t_logs, FIF.MARKET, _T("Логи польотів")), (self.t_elrs, FIF.WIFI, "ELRS / CRSF"),
                         (self.t_can, FIF.LINK, "DroneCAN"), (self.t_flash, FIF.DOWNLOAD, _T("Прошивка")),
                         (self.t_sitl, FIF.ROBOT, _T("SITL і ROS 2")), (self.t_calc, FIF.UNIT, _T("Розрахунки"))):
            self.tabs.addTab(w, theme_icon(ic), t)
        self.tabs.setUsesScrollButtons(True)
        lay.addWidget(self.tabs, 1)
        self.mav.vehicle_changed.connect(self._vehicle_changed)
        self.mav.statustext.connect(self.t_flight.on_statustext)
        self.mav.ack.connect(lambda c, r: self.log_note(_TF("{0}: {1}", c, r), "ok" if r == "ACCEPTED" else "warn"))
        self.mav.lost.connect(lambda: self.log_note(_T("⚠ Немає HEARTBEAT від апарата > 3 с"), "warn"))
        for s in (self.mav, self.msp, self.crsf):
            s.message.connect(self.t_insp.on_msg)
        self.can.transfer.connect(self.t_insp.on_can)
        self._ui = QTimer(self, interval=250, timeout=self._refresh)
        self._ui.start()

    def heightForWidth(self, width):
        # оболонка кладе сторінку в QScrollArea, а та бере висоту з heightForWidth («бажана» висота з
        # перенесенням рядків) — сторінка ставала вищою за вікно; беремо мінімальну висоту
        return self.minimumSizeHint().height()

    # ------------------------------ підключення ------------------------------
    def _conn_bar(self):
        c = Card()
        g = QHBoxLayout()
        g.setSpacing(8)
        self.kind = ComboBox()
        for k, t, ic in (("serial", _T("USB / Serial"), FIF.CONNECT), ("udp", "UDP", FIF.WIFI), ("tcp", "TCP", FIF.GLOBE),
                         ("sim", _T("Симулятор"), FIF.ROBOT)):
            self.kind.addItem(t, ic, userData=k)
        self.kind.setCurrentIndex(max(0, self.kind.findData(settings.get("drone_kind") or "sim")))
        self.kind.currentIndexChanged.connect(self._kind_changed)
        g.addWidget(self.kind)
        self.port = EditableComboBox()
        self.port.setMinimumWidth(170)
        self.port.setPlaceholderText(_T("порт"))
        g.addWidget(self.port)
        self.baud = EditableComboBox()
        self.baud.addItems(BAUDS)
        self.baud.setText(str(settings.get("drone_baud") or 115200))
        self.baud.setFixedWidth(110)
        g.addWidget(self.baud)
        self.host = LineEdit()
        self.host.setPlaceholderText(_T("хост"))
        self.host.setText(settings.get("drone_host") or "127.0.0.1")
        self.host.setFixedWidth(140)
        g.addWidget(self.host)
        self.netport = LineEdit()
        self.netport.setText(str(settings.get("drone_netport") or 14550))
        self.netport.setFixedWidth(80)
        self.netport.setToolTip(_T("UDP: локальний порт, який слухаємо (14550 — стандарт GCS). TCP: порт апарата (5760 — SITL)"))
        g.addWidget(self.netport)
        self.simgen = ComboBox()
        for k, t in SIM_GENS:
            self.simgen.addItem(t, userData=k)
        self.simgen.setCurrentIndex(max(0, self.simgen.findData(settings.get("drone_sim") or "mavlink")))
        g.addWidget(self.simgen)
        g.addWidget(BodyLabel(_T("Протокол")))
        self.protocol = ComboBox()
        for k, t in PROTOCOLS:
            self.protocol.addItem(t, userData=k)
        self.protocol.setCurrentIndex(max(0, self.protocol.findData(settings.get("drone_proto") or "auto")))
        g.addWidget(self.protocol)
        self.btn_conn = PrimaryPushButton(_T("Підключити"))
        self.btn_conn.setMinimumWidth(130)
        self.btn_conn.clicked.connect(self.toggle_connection)
        self.chip = StatusBadge(_T("не підключено"), "neutral")
        self.fwd = QCheckBox(_T("↗ GCS"))
        self.fwd.setToolTip(_T("Пересилати MAVLink у QGroundControl / Mission Planner по UDP (вони слухають 14550). "
                               "Команди від GCS ідуть в апарат через це ж підключення."))
        self.fwd.toggled.connect(self._toggle_forward)
        g.addWidget(self.fwd)
        self.fwd_to = LineEdit()
        self.fwd_to.setText(settings.get("drone_fwd") or "127.0.0.1:14550")
        self.fwd_to.setFixedWidth(130)
        self.fwd_to.setToolTip(_T("Куди пересилати: хост:порт"))
        g.addWidget(self.fwd_to)
        self.traffic = CaptionLabel("")
        set_secondary(self.traffic)
        g.addWidget(self.traffic, 1)
        g.addWidget(self.btn_conn)
        c.body.addLayout(g)
        self._kind_changed()
        self._fill_ports()
        return c

    def _fill_ports(self):
        try:
            from serial_tools.ports import list_serial_ports
            ports = list_serial_ports()
        except Exception:
            ports = []
        cur = self.port.text() or settings.get("drone_port") or ""
        self.port.clear()
        for p in ports:
            self.port.addItem(p.device)
        if cur:
            self.port.setText(cur)
        elif ports:
            self.port.setText(ports[0].device)

    def _kind_changed(self, *_):
        k = self.kind.currentData()
        self.port.setVisible(k == "serial")
        self.baud.setVisible(k == "serial")
        self.host.setVisible(k in ("udp", "tcp"))
        self.netport.setVisible(k in ("udp", "tcp"))
        self.simgen.setVisible(k == "sim")
        if k == "udp":
            self.host.setPlaceholderText(_T("необов'язково: куди слати"))
        elif k == "tcp":
            self.host.setPlaceholderText(_T("хост"))
        if k == "serial":
            self._fill_ports()

    def toggle_connection(self):
        if self.link.is_open():
            self.disconnect_link()
            return
        k = self.kind.currentData()
        settings.put(drone_kind=k, drone_proto=self.protocol.currentData(), drone_baud=self.baud.text(),
                     drone_port=self.port.text(), drone_host=self.host.text(), drone_netport=self.netport.text(),
                     drone_sim=self.simgen.currentData())
        self.proto = None
        self._detect = None
        want = self.protocol.currentData()
        if k == "sim":
            want = self.simgen.currentData() if want == "auto" else want
        for s in (self.mav, self.msp, self.crsf, self.can):
            s.reset()
        self.t_insp.clear()
        self.t_map.map.clear()
        self.t_map._redraw()
        if want != "auto":
            self._set_proto(want)
        else:
            self._detect = _ProtoDetect()
            self._probe_n = 0
        try:
            if k == "serial":
                dev = self.port.text().strip()
                if not dev:
                    raise ValueError(_T("Оберіть порт"))
                self.link.open_serial(dev, int(self.baud.text() or 115200))
            elif k == "udp":
                host = self.host.text().strip()
                self.link.open_udp(int(self.netport.text() or 14550), host if host not in ("", "0.0.0.0") else "",
                                   0 if not host else int(self.netport.text() or 14550))
            elif k == "tcp":
                self.link.open_tcp(self.host.text().strip() or "127.0.0.1", int(self.netport.text() or 5760))
            else:
                self.link.open_sim(self.simgen.currentData())
        except (ValueError, OSError) as e:
            self.notify.emit(_T("Дрони"), str(e), "err")
            return
        self.chip.set(_T("підключення…"), "warn")
        self.btn_conn.setText(_T("Відключити"))

    def connect_udp(self, port=14550):
        """Для SITL: підключитися як GCS на UDP-порт."""
        if self.link.is_open():
            self.disconnect_link()
        self.kind.setCurrentIndex(self.kind.findData("udp"))
        self.netport.setText(str(port))
        self.host.setText("")
        self.protocol.setCurrentIndex(self.protocol.findData("mavlink"))
        self.toggle_connection()
        self.tabs.setCurrentWidget(self.t_flight)

    def disconnect_link(self):
        for s in (self.mav, self.msp):
            s.stop()
        if self.proto == "dronecan":
            self.can.stop()
        self.msp.set_motors(None) if self.msp.motor_test else None
        self.link.close()

    def _set_proto(self, p):
        self.proto = p
        names = dict(PROTOCOLS)
        self.log_note(_TF("Протокол: {0}", names.get(p, p)), "ok")
        if self.link.is_open():
            self._start_session()
        tab = {"mavlink": self.t_flight, "msp": self.t_bf, "crsf": self.t_elrs, "dronecan": self.t_can}.get(p)
        if tab is not None and self.tabs.currentWidget() in (self.t_flight, self.t_bf, self.t_elrs, self.t_can):
            self.tabs.setCurrentWidget(tab)
        if self._detect is not None:
            buf, self._detect = bytes(self._detect.buf), None
            self._route(buf, time.time())

    def _start_session(self):
        if self.proto == "mavlink":
            self.mav.start()
        elif self.proto == "msp":
            self.msp.start()
        elif self.proto == "crsf":
            QTimer.singleShot(300, self.crsf.ping)
        elif self.proto == "dronecan":
            self.can.listen_only = self.t_can.listen.isChecked()
            self.can.allocator = self.t_can.alloc.isChecked()
            self.can.local_id = self.t_can.local_id.value()
            self.can.start(self.t_can.bitrate.currentData())

    def _on_opened(self):
        self.chip.set(_TF("відкрито · {0}", self.link.describe()), "ok")
        if self.proto:
            self._start_session()

    def _on_closed(self, reason):
        for s in (self.mav, self.msp):
            s.stop()
        self.chip.set(_T("не підключено"), "neutral")
        self.btn_conn.setText(_T("Підключити"))
        if reason:
            self.log_note(reason, "dim")

    def _toggle_forward(self, on):
        from .forward import MavForwarder
        if self.forwarder is None:
            self.forwarder = MavForwarder(self)
            self.forwarder.to_vehicle.connect(self._write)
            self.forwarder.state.connect(lambda t: self.log_note(t, "dim"))
        if not on:
            self.forwarder.stop()
            self.fwd_to.setEnabled(True)
            return
        txt = self.fwd_to.text().strip() or "127.0.0.1:14550"
        host, _, port = txt.rpartition(":")
        try:
            port = int(port)
            host = host or "127.0.0.1"
            if self.kind.currentData() == "udp" and self.link.is_open() and host in ("127.0.0.1", "localhost") \
                    and str(port) == self.netport.text().strip():
                raise ValueError(_T("цей порт слухаємо ми самі — оберіть інший (наприклад 14551)"))
            self.forwarder.start("127.0.0.1" if host == "localhost" else host, port)
        except (ValueError, OSError) as e:
            self.notify.emit(_T("Пересилання"), str(e), "err")
            self.fwd.blockSignals(True)
            self.fwd.setChecked(False)
            self.fwd.blockSignals(False)
            return
        settings.put(drone_fwd=txt)
        self.fwd_to.setEnabled(False)

    def _write(self, b):
        if self.link.is_open():
            self.link.write(b)

    def _on_data(self, data, ts):
        if self.proto is None and self._detect is not None:
            p = self._detect.feed(data)
            if p:
                self._set_proto(p)
            return
        self._route(data, ts)

    def _route(self, data, ts):
        if self.proto == "mavlink":
            self.mav.feed(data, ts)
            if self.forwarder is not None and self.forwarder.active():
                self.forwarder.feed(data)
        elif self.proto == "msp":
            self.msp.feed(data, ts)
        elif self.proto == "crsf":
            self.crsf.feed(data, ts)
        elif self.proto == "dronecan":
            self.can.feed(data, ts)

    def _probe(self):
        """Автовизначення: якщо пристрій мовчить — обережно запитати (MSP відповідає лише на запити)."""
        from serial_tools.protocols.fc import msp_v1
        self._probe_n += 1
        if self._probe_n in (4, 10, 16):
            self.link.write(msp_v1(1) + msp_v1(2))
        if self._probe_n == 40:
            self.log_note(_T("Автовизначення: даних, схожих на відомий протокол, немає. Перевірте швидкість порту "
                             "або оберіть протокол вручну."), "warn")

    def _vehicle_changed(self):
        self.t_flight.mav_vehicle()

    # ------------------------------ оновлення ------------------------------
    def _refresh(self):
        if self.link.is_open():
            self.traffic.setText(_TF("↓ {0} · ↑ {1}", _bytes(self.link.rx), _bytes(self.link.tx)))
            if self.proto is None and self._detect is not None:
                self._probe()
        if not self.isVisible():
            return
        w = self.tabs.currentWidget()
        if hasattr(w, "refresh"):
            w.refresh()
        if w is not self.t_map and self.proto == "mavlink":
            self.t_map.feed_position()

    def log_note(self, text, kind="dim"):
        self.t_flight.log.log(text, kind)

    def summary(self):
        """Єдиний зріз стану апарата незалежно від протоколу — для «Політ» і карти."""
        if self.proto == "mavlink":
            s = self.mav.summary()
            s["src"] = "mavlink"
            return s
        if self.proto == "msp":
            m = self.msp.summary()
            g = m.get("gps") or {}
            out = {"src": "msp", "connected": m["connected"], "autopilot": {"BTFL": "Betaflight", "INAV": "INAV"}.get(
                m.get("variant"), m.get("variant")), "type": m.get("board"), "mode": m.get("mode"), "armed": m.get("armed"),
                "roll": m.get("roll"), "pitch": m.get("pitch"), "heading": m.get("yaw"), "vbat": m.get("vbat"),
                "ibat": m.get("ibat"), "mah": m.get("mah"), "bat_pct": m.get("bat_pct"), "rssi": m.get("rssi"),
                "alt": m.get("baro"), "climb": m.get("vario")}
            if m.get("cells") and m.get("vbat"):
                out["cell_avg"] = m["vbat"] / m["cells"]
            if g:
                out.update(lat=g.get("lat"), lon=g.get("lon"), sats=g.get("sats"), fix_type=3 if g.get("fix") else 0,
                           fix=_T("3D") if g.get("fix") else _T("немає"), gs=(g.get("speed_kmh") or 0) / 3.6)
            return out
        if self.proto == "crsf":
            st = self.crsf.state()
            b, g, a, ln = st.get("battery") or {}, st.get("gps") or {}, st.get("attitude") or {}, st.get("link") or {}
            out = {"src": "crsf", "connected": bool(ln or b or g), "autopilot": "CRSF", "mode": st.get("mode"),
                   "roll": a.get("roll"), "pitch": a.get("pitch"), "heading": a.get("yaw"), "vbat": b.get("voltage"),
                   "ibat": b.get("current"), "mah": b.get("mah"), "bat_pct": b.get("remaining"),
                   "rssi": ln.get("rssi1"), "lq": ln.get("lq")}
            if g:
                out.update(lat=g.get("lat"), lon=g.get("lon"), sats=g.get("sats"), alt=g.get("alt"),
                           gs=(g.get("speed_kmh") or 0) / 3.6, fix_type=3 if g.get("sats", 0) >= 4 else 0,
                           fix="3D" if g.get("sats", 0) >= 4 else "—")
            return out
        return {"connected": False}

    # ------------------------------ життєвий цикл ------------------------------
    def busy(self):
        return bool(self.msp.motor_test) or self.t_sitl.runner.running() or self.mav.params_loading() \
            or self.t_flash.busy() or self.mav.logs_busy()

    def shutdown(self):
        try:
            if self.msp.motor_test:
                self.msp.set_motors(None)
            self.t_sitl.runner.stop()
            if self.forwarder is not None:
                self.forwarder.stop()
            self.disconnect_link()
        except Exception:
            pass


def _bytes(n):
    for u in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} GB"


# =============================================== Політ ===============================================
class FlightTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        left = QVBoxLayout()
        self.att = AttitudeIndicator()
        self.att.setMinimumSize(220, 220)
        left.addWidget(self.att, 1)
        self.ident = QLabel(_T("Апарат не підключено"))
        self.ident.setWordWrap(True)
        self.ident.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = self.ident.font()
        f.setBold(True)
        self.ident.setFont(f)
        left.addWidget(self.ident)
        lay.addLayout(left, 2)
        right = QVBoxLayout()
        grid = QGridLayout()
        grid.setSpacing(8)
        self.g = {}
        for i, (k, title, unit) in enumerate((("mode", _T("Режим"), ""), ("armed", _T("Стан"), ""),
                                              ("bat", _T("Батарея"), "V"), ("cur", _T("Струм"), "A"),
                                              ("gps", "GPS", ""), ("alt", _T("Висота"), "m"),
                                              ("spd", _T("Швидкість"), "m/s"), ("home", _T("До дому"), "m"),
                                              ("link", _T("Зв'язок"), ""), ("sens", _T("Датчики"), ""))):
            w = Gauge(title, unit)
            self.g[k] = w
            grid.addWidget(w, i // 5, i % 5)
        right.addLayout(grid)
        # дії
        act = Card(_T("Керування (MAVLink)"))
        r1 = QHBoxLayout()
        # Arm і Disarm мають розрізнятися з першого погляду: різні іконки й кольори станів теми
        self.b_arm = PushButton(FIF.PLAY_SOLID.colored(QColor(tok(False)["warning"]), QColor(tok(True)["warning"])),
                                _T("Arm"))
        self.b_arm.setToolTip(_T("Увімкнути мотори (arm)"))
        self.b_arm.clicked.connect(lambda: self._arm(True))
        self.b_disarm = PushButton(FIF.PAUSE_BOLD.colored(QColor(tok(False)["danger"]), QColor(tok(True)["danger"])),
                                   _T("Disarm"))
        self.b_disarm.setToolTip(_T("Вимкнути мотори (disarm)"))
        self.b_disarm.clicked.connect(lambda: self._arm(False))
        self.mode = ComboBox()
        self.mode.setMinimumWidth(150)
        self.b_mode = PushButton(_T("Встановити режим"))
        self.b_mode.clicked.connect(self._set_mode)
        for w in (self.b_arm, self.b_disarm, self.mode, self.b_mode):
            r1.addWidget(w)
        r1.addStretch(1)
        act.body.addLayout(r1)
        # «Перезавантажити FC» — у першому рядку праворуч: другий рядок коротшій, вкладка вміщається в 1366 px
        r2 = QHBoxLayout()
        self.to_alt = QDoubleSpinBox()
        self.to_alt.setRange(1, 500)
        self.to_alt.setValue(10)
        self.to_alt.setSuffix(" m")
        b_to = PushButton(FIF.UP, _T("Зліт"))
        b_to.clicked.connect(lambda: self._confirm(_TF("Зліт на {0:.0f} м? Апарат має бути в режимі GUIDED (ArduPilot) і "
                                                       "озброєний.", self.to_alt.value()),
                                                   lambda: self.page.mav.command("takeoff", param7=self.to_alt.value())))
        b_land = PushButton(FIF.DOWNLOAD, _T("Посадка"))
        b_land.clicked.connect(lambda: self.page.mav.command("land"))
        b_rtl = PushButton(FIF.HOME, _T("RTL"))
        b_rtl.clicked.connect(lambda: self.page.mav.command("rtl"))
        b_cal = PushButton(FIF.SEND, _T("Калібрування…"))
        menu = QMenu(b_cal)
        for k, t in (("gyro", _T("Гіроскоп")), ("accel", _T("Акселерометр (6 положень)")), ("level", _T("Рівень горизонту")),
                     ("mag", _T("Компас")), ("baro", _T("Барометр / тиск")), ("esc", _T("ESC (калібрування газу)"))):
            menu.addAction(t, lambda kk=k, tt=t: self._confirm(_TF("Почати калібрування: {0}? Лише на землі, без пропелерів.",
                                                                   tt), lambda: self.page.mav.calibrate(kk)))
        b_cal.setMenu(menu)
        b_reb = PushButton(FIF.SYNC, _T("Перезавантажити FC"))
        b_reb.clicked.connect(lambda: self._confirm(_T("Перезавантажити польотник? Лише на землі."), self.page.mav.reboot))
        r1.addWidget(b_reb)
        for w in (self.to_alt, b_to, b_land, b_rtl, b_cal):
            r2.addWidget(w)
        r2.addStretch(1)
        act.body.addLayout(r2)
        self.act = act
        right.addWidget(act)
        self.log = LogView(3000)
        self.log.setPlaceholderText(_T("STATUSTEXT від апарата, підтвердження команд, події підключення"))
        right.addWidget(self.log, 1)
        lay.addLayout(right, 5)
        self._modes_for = None

    def mav_vehicle(self):
        v = self.page.mav.vehicle()
        key = (v or {}).get("autopilot"), (v or {}).get("type")
        if v and key != self._modes_for:
            self._modes_for = key
            self.mode.clear()
            for name, args in mode_list(v):
                self.mode.addItem(name, userData=args)

    def _arm(self, on):
        if on:
            self._confirm(_T("Озброїти апарат? Мотори можуть почати обертатися. Переконайтеся, що люди на безпечній відстані "
                             "(або пропелери зняті)."), lambda: self.page.mav.arm(True))
        else:
            v = self.page.summary()
            force = False
            if v.get("landed") == "IN_AIR" or (v.get("rel_alt") or 0) > 1.5:
                r = QMessageBox.warning(self, _T("Disarm у повітрі"),
                                        _T("Апарат, схоже, у повітрі! Disarm зупинить мотори — він впаде. Примусово вимкнути?"),
                                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if r != QMessageBox.StandardButton.Yes:
                    return
                force = True
            self.page.mav.arm(False, force=force)

    def _set_mode(self):
        args = self.mode.currentData()
        if args is not None:
            self.page.mav.set_mode(args)

    def _confirm(self, text, fn):
        if QMessageBox.question(self, _T("Підтвердження"), text) == QMessageBox.StandardButton.Yes:
            fn()

    def on_statustext(self, ts, sev, text):
        self.log.log(f"[{SEV_NAME.get(sev, sev)}] {text}", SEV_KIND.get(sev, "rx"))

    def refresh(self):
        s = self.page.summary()
        self.act.setEnabled(self.page.proto == "mavlink" and bool(s.get("connected")))
        if not s.get("connected"):
            self.att.set_attitude(None, None, None)
            for g in self.g.values():
                g.set("—", "", None, "dim")
            if self.page.proto in (None, "mavlink"):
                self.ident.setText(_T("Апарат не підключено") if not self.page.link.is_open() else _T("Чекаю на дані…"))
            else:
                self.ident.setText(_TF("Протокол {0}: дані польоту — у його вкладці", self.page.proto))
            return
        self.ident.setText(" · ".join(str(x) for x in (s.get("autopilot"), s.get("type"),
                                                     _TF("sys {0}", s["sys"]) if s.get("sys") else None) if x))
        self.att.set_attitude(s.get("roll"), s.get("pitch"), s.get("heading"))
        self.g["mode"].set(str(s.get("mode") or "—"), s.get("landed") or "", None, "info")
        armed = s.get("armed")
        self.g["armed"].set(_T("ARMED") if armed else _T("disarmed") if armed is not None else "—",
                            str(s.get("status") or ""), None, "err" if armed else "ok")
        v, pct = s.get("vbat"), s.get("bat_pct")
        cells = s.get("cells")
        cell = min(cells) if cells else s.get("cell_avg")
        bkind = "ok" if cell is None or cell > 3.6 else "warn" if cell > 3.45 else "err"
        if pct is not None and pct < 20:
            bkind = "err"
        self.g["bat"].set(_f(v, "{:.2f}"), (_TF("{0}% · ", pct) if pct is not None else "") +
                          (_TF("банка {0:.2f} В", cell) if cell else ""), (pct or 0) / 100 if pct is not None else None, bkind)
        self.g["cur"].set(_f(s.get("ibat")), _TF("{0} мА·год", s["mah"]) if s.get("mah") is not None else "", None, "ok")
        ft = s.get("fix_type")
        gk = "ok" if (ft or 0) >= 3 else "warn" if (ft or 0) >= 2 else "err"
        self.g["gps"].set(str(s.get("fix") or "—"), (_TF("{0} супутн.", s["sats"]) if s.get("sats") is not None else "") +
                          (f" · HDOP {s['hdop']:.1f}" if s.get("hdop") else ""), None, gk if s.get("fix") else "dim")
        alt = s.get("rel_alt", s.get("alt"))
        self.g["alt"].set(_f(alt), _TF("набір {0:+.1f} м/с", s["climb"]) if s.get("climb") is not None else "", None, "ok")
        self.g["spd"].set(_f(s.get("gs")), _TF("повітр. {0:.1f}", s["aspd"]) if s.get("aspd") else "", None, "ok")
        self.g["home"].set(_f(s.get("home_dist"), "{:.0f}"), _T("дім заданий") if s.get("home") else _T("дім невідомий"),
                           None, "ok" if s.get("home") else "dim")
        if s.get("src") == "mavlink":
            age = s.get("hb_age")
            lk = "ok" if age is not None and age < 2 else "warn" if age is not None and age < 4 else "err"
            self.g["link"].set(_TF("{0:.1f} с", age) if age is not None else "—",
                               _TF("втрачено пакетів: {0}", s.get("lost_pkts", 0)) + (f" · RSSI {s['rssi']}" if s.get("rssi")
                                                                                      not in (None, 255) else ""), None, lk)
            bad = s.get("sensors_bad") or []
            self.g["sens"].set(_T("OK") if not bad else _TF("{0} збій", len(bad)), ", ".join(bad), None,
                               "ok" if not bad else "err")
        else:
            lq = s.get("lq")
            self.g["link"].set(f"LQ {lq}%" if lq is not None else (f"RSSI {s['rssi']}" if s.get("rssi") is not None else "—"),
                               f"RSSI {s['rssi']}" if lq is not None and s.get("rssi") is not None else "", (lq or 0) / 100
                               if lq is not None else None, "ok" if (lq or 100) > 70 else "warn")
            self.g["sens"].set("—", "", None, "dim")


# =============================================== Карта ===============================================
class MapTab(QWidget):
    """Карта з живим положенням апарата і редактор плану: місія, геозона (полігон), точки збору.
    Клік на карті додає точку (у режимі редагування), точки місії перетягуються мишею."""
    KINDS = [(0, _T("Місія")), (1, _T("Геозона (полігон)")), (2, _T("Точки збору (rally)"))]

    def __init__(self, page):
        super().__init__()
        from . import mission as M
        self.M = M
        self.page = page
        self.plan = {0: [], 1: [], 2: []}
        self.home_item = None
        self._filling = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        sp = QSplitter()
        self.map = GeoMap()
        self.map.clicked.connect(self._map_click)
        self.map.point_moved.connect(self._point_moved)
        self.map.point_picked.connect(lambda k: self._select_mission_index(k))
        sp.addWidget(self.map)
        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(8, 0, 0, 0)
        r = QHBoxLayout()
        self.tiles = QCheckBox(_T("Підкладка OpenStreetMap"))
        self.tiles.setToolTip(_T("Завантажує тайли з tile.openstreetmap.org (потрібен інтернет; координати видимої області "
                                 "йдуть на сервер OSM). Тайли кешуються на диску."))
        self.tiles.setChecked(bool(settings.get("drone_osm")))
        self.tiles.toggled.connect(lambda on: (self.map.set_tiles(on), settings.put(drone_osm=on)))
        self.map.set_tiles(self.tiles.isChecked())
        r.addWidget(self.tiles)
        self.follow = QCheckBox(_T("Стежити"))
        self.follow.setChecked(True)
        self.follow.toggled.connect(lambda on: setattr(self.map, "follow", on))
        r.addWidget(self.follow)
        sl.addLayout(r)
        r = QHBoxLayout()
        b = PushButton(FIF.FIT_PAGE, _T("Вписати"))
        b.clicked.connect(self.map.fit)
        r.addWidget(b)
        b = PushButton(FIF.BROOM, _T("Очистити трек"))
        b.clicked.connect(lambda: (self.map.track.clear(), self.map.update()))
        r.addWidget(b)
        sl.addLayout(r)
        # ---- редактор плану
        r = QHBoxLayout()
        self.kind = ComboBox()
        for _k, t in self.KINDS:
            self.kind.addItem(t)
        self.kind.currentIndexChanged.connect(self._fill)
        r.addWidget(self.kind, 1)
        self.edit = QCheckBox(_T("✎ Клік додає точку"))
        self.edit.setToolTip(_T("Клік на карті додає точку до вибраного плану; точки місії можна перетягувати"))
        self.edit.toggled.connect(lambda on: setattr(self.map, "editable", on))
        r.addWidget(self.edit)
        sl.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel(_T("Висота нових точок, м")))
        self.def_alt = QDoubleSpinBox()
        self.def_alt.setRange(0, 5000)
        self.def_alt.setValue(30)
        r.addWidget(self.def_alt)
        sl.addLayout(r)
        r = QHBoxLayout()
        self.b_mis = PushButton(FIF.DOWNLOAD, _T("З апарата"))
        self.b_mis.setToolTip(_T("Прочитати вибраний план (місію / геозону / точки збору) з апарата"))
        self.b_mis.clicked.connect(self._download)
        r.addWidget(self.b_mis)
        self.b_up = PrimaryPushButton(FIF.UP, _T("Записати в апарат"))
        self.b_up.clicked.connect(self._upload)
        r.addWidget(self.b_up)
        sl.addLayout(r)
        self.mis_prog = QProgressBar()
        self.mis_prog.setVisible(False)
        sl.addWidget(self.mis_prog)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", _T("Команда"), _T("Координати"), _T("Висота")])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setToolTip(_T("Подвійний клік по команді, координатах чи висоті — редагувати"))
        self.table.itemChanged.connect(self._cell_edited)
        self.table.itemSelectionChanged.connect(self._sel_changed)
        sl.addWidget(self.table, 1)
        r = QHBoxLayout()
        for txt, tip, fn in (("▲", _T("Вище"), lambda: self._move(-1)), ("▼", _T("Нижче"), lambda: self._move(1)),
                             ("✕", _T("Видалити вибрані"), self._delete)):
            b = PushButton(txt)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            r.addWidget(b)
        b = PushButton(FIF.ADD, _T("Дія"))
        b.setToolTip(_T("Додати до місії елемент без координат"))
        menu = QMenu(b)
        for c in (self.M.TAKEOFF, self.M.RTL, self.M.LAND, 178, 183, 206):
            menu.addAction(self.M.cmd_name(c), lambda cc=c: self._add_cmd(cc))
        b.clicked.connect(lambda: menu.exec(b.mapToGlobal(b.rect().bottomLeft())))
        r.addWidget(b)
        b = PushButton(_T("Очистити"))
        b.clicked.connect(self._clear_plan)
        r.addWidget(b)
        sl.addLayout(r)
        r = QHBoxLayout()
        b = PushButton(FIF.FOLDER, _T("Відкрити…"))
        b.setToolTip(_T("Відкрити місію у форматі QGC WPL 110 (*.waypoints, Mission Planner / QGC)"))
        b.clicked.connect(self._open)
        r.addWidget(b)
        b = PushButton(FIF.SAVE, _T("Зберегти…"))
        b.setToolTip(_T("Зберегти місію у форматі QGC WPL 110"))
        b.clicked.connect(self._save)
        r.addWidget(b)
        sl.addLayout(r)
        sp.addWidget(side)
        sp.setSizes([800, 360])
        lay.addWidget(sp)
        page.mav.plan_loaded.connect(self._loaded)
        page.mav.plan_uploaded.connect(self._uploaded)
        page.mav.mission_progress.connect(lambda a, b: (self.mis_prog.setMaximum(b), self.mis_prog.setValue(a)))

    # ------------------------------ модель ------------------------------
    def cur_kind(self):
        return self.KINDS[self.kind.currentIndex()][0]

    def set_plan(self, kind, items):
        self.plan[kind] = [dict(x) for x in items if not x.get("home")]
        if kind == 0:
            hm = [x for x in items if x.get("home")]
            if hm:
                self.home_item = dict(hm[0])
        self._redraw()
        if kind == self.cur_kind():
            self._fill()

    def _redraw(self):
        self.map.set_mission([(x["lat"], x["lon"], k + 1) for k, x in enumerate(self.plan[0])
                              if self.M.has_position(x["command"]) and (x["lat"] or x["lon"])])
        self.map.fence = [(x["lat"], x["lon"]) for x in self.plan[1]]
        self.map.rally = [(x["lat"], x["lon"]) for x in self.plan[2]]
        self.map.update()

    def _fill(self, *_):
        self._filling = True
        items = self.plan[self.cur_kind()]
        self.table.setRowCount(len(items))
        for i, it in enumerate(items):
            coords = f"{it['lat']:.7f}, {it['lon']:.7f}" if self.M.has_position(it["command"]) else "—"
            vals = (str(i + 1), self.M.cmd_name(it["command"]), coords, f"{it['alt']:.1f}")
            for c, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                if c == 0:
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(i, c, cell)
        self._filling = False

    def _cell_edited(self, cell):
        if self._filling:
            return
        items = self.plan[self.cur_kind()]
        r, c = cell.row(), cell.column()
        if not 0 <= r < len(items):
            return
        it = items[r]
        txt = cell.text().strip()
        try:
            if c == 1:
                it["command"] = self.M.cmd_id(txt)
                it["cmd"] = self.M.cmd_name(it["command"])
            elif c == 2:
                la, lo = (float(x) for x in txt.replace(";", ",").split(","))
                if not (-90 <= la <= 90 and -180 <= lo <= 180):
                    raise ValueError(_T("координати поза межами"))
                it["lat"], it["lon"] = la, lo
            elif c == 3:
                it["alt"] = float(txt.replace(",", "."))
        except ValueError as e:
            self.page.notify.emit(_T("План"), str(e) or _T("некоректне значення"), "warn")
        self._fill()
        self._redraw()

    def _rows(self):
        return sorted({i.row() for i in self.table.selectedIndexes()})

    def _sel_changed(self):
        rows = self._rows()
        if self.cur_kind() == 0 and rows:
            # номер мітки на карті = позиція в плані + 1
            self.map.selected = rows[0] + 1
        else:
            self.map.selected = None
        self.map.update()

    def _select_mission_index(self, k):
        """k — індекс у map.mission → рядок таблиці місії."""
        if self.cur_kind() != 0:
            self.kind.setCurrentIndex(0)
        label = self.map.mission[k][2]
        self.table.selectRow(int(label) - 1)

    def _map_click(self, lat, lon):
        if not self.edit.isChecked():
            return
        kind = self.cur_kind()
        alt = self.def_alt.value()
        if kind == 0:
            items = self.plan[0]
            if not items:
                items.append(self.M.item(self.M.TAKEOFF, 0, 0, alt))
            rows = self._rows()
            pos = rows[-1] + 1 if rows else len(items)
            items.insert(pos, self.M.item(self.M.WAYPOINT, lat, lon, alt))
        elif kind == 1:
            self.plan[1] = self.M.fence_items([(x["lat"], x["lon"]) for x in self.plan[1]] + [(lat, lon)])
            pos = len(self.plan[1]) - 1
        else:
            self.plan[2].append(self.M.item(self.M.RALLY_PT, lat, lon, alt))
            pos = len(self.plan[2]) - 1
        self._fill()
        self._redraw()
        self.table.selectRow(pos)

    def _point_moved(self, k, lat, lon):
        label = self.map.mission[k][2]
        it = self.plan[0][int(label) - 1]
        it["lat"], it["lon"] = lat, lon
        if self.cur_kind() == 0:
            self._fill()

    def _add_cmd(self, c):
        if self.cur_kind() != 0:
            self.kind.setCurrentIndex(0)
        rows = self._rows()
        pos = rows[-1] + 1 if rows else len(self.plan[0])
        self.plan[0].insert(pos, self.M.item(c, 0, 0, self.def_alt.value() if c == self.M.TAKEOFF else 0))
        self._fill()
        self._redraw()

    def _move(self, d):
        rows = self._rows()
        items = self.plan[self.cur_kind()]
        if len(rows) != 1 or not 0 <= rows[0] + d < len(items):
            return
        i = rows[0]
        items[i], items[i + d] = items[i + d], items[i]
        self._after_change()
        self.table.selectRow(i + d)

    def _delete(self):
        items = self.plan[self.cur_kind()]
        for i in reversed(self._rows()):
            del items[i]
        self._after_change()

    def _clear_plan(self):
        self.plan[self.cur_kind()] = []
        self._after_change()

    def _after_change(self):
        if self.cur_kind() == 1:
            self.plan[1] = self.M.fence_items([(x["lat"], x["lon"]) for x in self.plan[1]])
        self._fill()
        self._redraw()

    # ------------------------------ апарат ------------------------------
    def _need_vehicle(self):
        if self.page.proto != "mavlink" or not self.page.mav.vehicle():
            self.page.notify.emit(_T("Дрони"), _T("Підключіться до MAVLink-апарата"), "warn")
            return False
        if self.page.mav.plan_busy():
            self.page.notify.emit(_T("План"), _T("Обмін планом з апаратом ще триває — зачекайте"), "warn")
            return False
        return True

    def _download(self):
        if not self._need_vehicle():
            return
        self.mis_prog.setVisible(True)
        self.mis_prog.setValue(0)
        self.page.mav.download_mission(self.cur_kind())

    def _loaded(self, kind, items):
        self.mis_prog.setVisible(False)
        self.set_plan(kind, items)
        if kind == 0 and self.home_item and not self.map.home and (self.home_item["lat"] or self.home_item["lon"]):
            self.map.home = (self.home_item["lat"], self.home_item["lon"])
        self.map.fit()
        self.page.log_note(_TF("{0}: {1} елементів", dict(self.KINDS)[kind], len(self.plan[kind])), "ok")

    def _upload(self):
        if not self._need_vehicle():
            return
        kind = self.cur_kind()
        items = self.plan[kind]
        warn = self.M.check(items, kind)
        text = _TF("Записати в апарат: {0}, {1} елементів?", dict(self.KINDS)[kind], len(items))
        if not items:
            text = _TF("План «{0}» порожній — очистити його в апараті?", dict(self.KINDS)[kind])
        if warn:
            text += "\n\n⚠ " + "\n⚠ ".join(warn)
        if QMessageBox.question(self, _T("Запис плану"), text) != QMessageBox.StandardButton.Yes:
            return
        self.mis_prog.setVisible(True)
        self.mis_prog.setValue(0)
        self.page.mav.upload_plan(items, kind)

    def _uploaded(self, kind, ok, result):
        self.mis_prog.setVisible(False)
        name = dict(self.KINDS)[kind]
        if ok:
            self.page.notify.emit(_T("План"), _TF("{0}: записано в апарат", name), "ok")
            self.page.log_note(_TF("{0}: записано ({1})", name, result), "ok")
        else:
            self.page.notify.emit(_T("План"), _TF("{0}: апарат відхилив запис — {1}", name, result), "err")

    # ------------------------------ файли ------------------------------
    def _open(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Відкрити місію"), settings.get("drone_log_dir") or "",
                                              _T("Місія (*.waypoints *.txt *.mission);;Усі (*)"))
        if not path:
            return
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                home, items = self.M.parse_wpl(f.read())
        except (OSError, ValueError) as e:
            self.page.notify.emit(_T("План"), str(e), "err")
            return
        if home:
            self.home_item = home
        self.kind.setCurrentIndex(0)
        self.set_plan(0, items)
        self.map.fit()
        self.page.log_note(_TF("Місію відкрито: {0} ({1} елементів)", os.path.basename(path), len(items)), "ok")

    def _save(self):
        items = self.plan[0]
        if not items:
            self.page.notify.emit(_T("План"), _T("Місія порожня"), "warn")
            return
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти місію"), "mission.waypoints", "Waypoints (*.waypoints *.txt)")
        if not path:
            return
        home = self.home_item
        if home is None and self.page.summary().get("home"):
            h = self.page.summary()["home"]
            home = self.M.item(self.M.WAYPOINT, h[0], h[1], 0, frame=self.M.FRAME_GLOBAL)
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.M.format_wpl(items, home))
        self.page.notify.emit(_T("Дрони"), _TF("Місію збережено: {0}", path), "ok")

    def feed_position(self):
        s = self.page.summary()
        if s.get("lat"):
            self.map.home = s.get("home")
            self.map.set_vehicle(s["lat"], s["lon"], s.get("heading"))

    def refresh(self):
        self.feed_position()


# =============================================== Параметри ===============================================
class ParamsTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.pending = {}           # name → нове значення (ще не записано)
        self._rows = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.b_load = PrimaryPushButton(FIF.DOWNLOAD, _T("Прочитати всі"))
        self.b_load.clicked.connect(self._download)
        r.addWidget(self.b_load)
        self.prog = QProgressBar()
        self.prog.setMaximumWidth(220)
        self.prog.setFormat("%v / %m")
        r.addWidget(self.prog)
        self.search = LineEdit()
        self.search.setPlaceholderText(_T("🔍 пошук: ATC_RAT, BATT_, FS_ …"))
        self.search.textChanged.connect(self._filter)
        r.addWidget(self.search, 1)
        self.only_changed = QCheckBox(_T("лише змінені"))
        self.only_changed.toggled.connect(self._filter)
        r.addWidget(self.only_changed)
        lay.addLayout(r)
        r = QHBoxLayout()
        self.b_write = PrimaryPushButton(FIF.UP, _T("Записати змінені"))
        self.b_write.clicked.connect(self._write)
        r.addWidget(self.b_write)
        b = PushButton(FIF.CANCEL, _T("Скасувати зміни"))
        b.clicked.connect(self._revert)
        r.addWidget(b)
        b = PushButton(FIF.SAVE, _T("Зберегти у файл"))
        b.clicked.connect(self._save)
        r.addWidget(b)
        b = PushButton(FIF.FOLDER, _T("Завантажити з файлу…"))
        b.setToolTip(_T("Значення з файлу стануть «зміненими» — перегляньте різницю й запишіть"))
        b.clicked.connect(self._load_file)
        r.addWidget(b)
        b = PushButton(FIF.SCROLL, _T("Порівняти два файли…"))
        b.clicked.connect(self._compare_files)
        r.addWidget(b)
        r.addStretch(1)
        lay.addLayout(r)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([_T("Параметр"), _T("Значення"), _T("Нове значення")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setFont(mono_font())
        self.table.itemChanged.connect(self._edited)
        self.table.setSortingEnabled(False)
        lay.addWidget(self.table, 1)
        self.hint = CaptionLabel(_T("Подвійний клік по «Нове значення» — змінити. Записується лише після «Записати змінені»; "
                              "апарат підтверджує кожен параметр (PARAM_VALUE)."))
        set_secondary(self.hint)
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        m = page.mav
        m.params_progress.connect(lambda a, b: (self.prog.setMaximum(max(1, b)), self.prog.setValue(a)))
        m.params_done.connect(self._done)
        m.param_changed.connect(self._confirmed)
        m.ack.connect(self._ack)

    def _download(self):
        if self.page.proto != "mavlink" or not self.page.mav.vehicle():
            self.page.notify.emit(_T("Дрони"), _T("Підключіться до MAVLink-апарата"), "warn")
            return
        self.table.setRowCount(0)
        self._rows.clear()
        self.page.mav.download_params()

    def _done(self, n):
        self._rebuild()
        missing = self.page.mav.param_total - len(self.page.mav.param_index)
        self.page.log_note(_TF("Параметри: {0}", n) + (_TF(" (не отримано {0})", missing) if missing > 0 else ""),
                           "ok" if missing <= 0 else "warn")

    def _rebuild(self):
        params = self.page.mav.params
        self.table.blockSignals(True)
        self.table.setRowCount(len(params))
        self._rows.clear()
        for i, name in enumerate(sorted(params)):
            self._rows[name] = i
            it = QTableWidgetItem(name)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(i, 0, it)
            it = QTableWidgetItem(_sv(params[name]))
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(i, 1, it)
            nv = self.pending.get(name)
            self.table.setItem(i, 2, QTableWidgetItem("" if nv is None else _sv(nv)))
            self._mark(i, name)
        self.table.blockSignals(False)
        self._filter()
        self._count()

    def _mark(self, row, name):
        it = self.table.item(row, 2)
        if it is None:
            return
        f = it.font()
        f.setBold(name in self.pending)
        it.setFont(f)
        it.setBackground(QColor(251, 191, 36, 60) if name in self.pending else QColor(0, 0, 0, 0))

    def _edited(self, it):
        if it.column() != 2:
            return
        name = self.table.item(it.row(), 0).text()
        txt = it.text().strip()
        if not txt:
            self.pending.pop(name, None)
        else:
            try:
                v = float(txt.replace(",", "."))
            except ValueError:
                self.table.blockSignals(True)
                it.setText("")
                self.table.blockSignals(False)
                return
            if abs(v - self.page.mav.params.get(name, v + 1)) < 1e-9:
                self.pending.pop(name, None)
            else:
                self.pending[name] = v
        self.table.blockSignals(True)
        self._mark(it.row(), name)
        self.table.blockSignals(False)
        self._count()

    def _count(self):
        self.b_write.setText(_TF("⬆ Записати змінені ({0})", len(self.pending)))
        self.b_write.setEnabled(bool(self.pending))

    def _filter(self, *_):
        q = self.search.text().strip().upper()
        only = self.only_changed.isChecked()
        for name, row in self._rows.items():
            hide = (q and q not in name.upper()) or (only and name not in self.pending)
            self.table.setRowHidden(row, bool(hide))

    def _write(self):
        if not self.pending:
            return
        lines = "\n".join(f"{k}: {_sv(self.page.mav.params.get(k))} → {_sv(v)}" for k, v in list(self.pending.items())[:25])
        more = len(self.pending) - 25
        if QMessageBox.question(self, _T("Записати параметри"), _TF("Записати {0} параметрів в апарат?\n\n{1}{2}",
                                                                    len(self.pending), lines,
                                                                    _TF("\n… і ще {0}", more) if more > 0 else "")) \
                != QMessageBox.StandardButton.Yes:
            return
        for k, v in self.pending.items():
            self.page.mav.set_param(k, v)

    def _confirmed(self, name, val):
        if name in self.pending and abs(self.pending[name] - val) <= 1e-4 * max(1.0, abs(val)):
            self.pending.pop(name)
        row = self._rows.get(name)
        if row is None:
            self._rebuild()
            return
        self.table.blockSignals(True)
        self.table.item(row, 1).setText(_sv(val))
        if name not in self.pending:
            self.table.item(row, 2).setText("")
        self._mark(row, name)
        self.table.blockSignals(False)
        self._count()

    def _ack(self, what, result):
        if what in self.pending:
            self.page.log_note(_TF("{0}: {1}", what, result), "warn")

    def _revert(self):
        self.pending.clear()
        self._rebuild()

    def _save(self):
        params = self.page.mav.params
        if not params:
            return
        v = self.page.mav.vehicle() or {}
        name = f"{(v.get('mode') or 'vehicle')}_{time.strftime('%Y%m%d_%H%M')}.param"
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти параметри"), name, "Params (*.param *.parm *.params *.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(format_param_file(params))
            self.page.notify.emit(_T("Дрони"), _TF("Збережено {0} параметрів", len(params)), "ok")

    def _load_file(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Файл параметрів"), "", "Params (*.param *.parm *.params *.txt);;*")
        if not path:
            return
        with open(path, encoding="utf-8", errors="replace") as f:
            data = parse_param_file(f.read())
        cur = self.page.mav.params
        unknown = [k for k in data if cur and k not in cur]
        diff = {k: v for k, v in data.items() if k in cur and abs(cur[k] - v) > 1e-6 * max(1.0, abs(v))}
        if not cur:
            self.page.notify.emit(_T("Дрони"), _T("Спершу прочитайте параметри з апарата"), "warn")
            show_diff(self, _TF("Файл {0}", os.path.basename(path)), data, {}, (_T("Файл"), ""))
            return
        self.pending.update(diff)
        self._rebuild()
        self.only_changed.setChecked(True)
        self.page.log_note(_TF("З файлу: {0} відрізняється, {1} невідомих апарату", len(diff), len(unknown)), "info")

    def _compare_files(self):
        a, _ = QFileDialog.getOpenFileName(self, _T("Перший файл"), "", "Params (*.param *.parm *.params *.txt);;*")
        if not a:
            return
        b, _ = QFileDialog.getOpenFileName(self, _T("Другий файл (скасуйте — порівняти з апаратом)"), os.path.dirname(a),
                                           "Params (*.param *.parm *.params *.txt);;*")
        with open(a, encoding="utf-8", errors="replace") as f:
            pa = parse_param_file(f.read())
        if b:
            with open(b, encoding="utf-8", errors="replace") as f:
                pb = parse_param_file(f.read())
            labels = (os.path.basename(a), os.path.basename(b))
        else:
            pb = dict(self.page.mav.params)
            labels = (os.path.basename(a), _T("апарат"))
        show_diff(self, _T("Порівняння параметрів"), pa, pb, labels)


def _sv(v):
    from .mav import _sv as f
    return "" if v is None else f(v)


def show_diff(parent, title, a, b, labels):
    d = QDialog(parent)
    d.setWindowTitle(title)
    d.resize(760, 560)
    lay = QVBoxLayout(d)
    rows = diff_params(a, b) if b else [(k, v, None) for k, v in sorted(a.items())]
    lay.addWidget(QLabel(_TF("Відмінностей: {0}", len(rows)) if b else _TF("Параметрів: {0}", len(rows))))
    t = QTableWidget(len(rows), 3)
    t.setHorizontalHeaderLabels([_T("Параметр"), labels[0], labels[1]])
    t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    t.verticalHeader().setVisible(False)
    t.setFont(mono_font())
    for i, (k, va, vb) in enumerate(rows):
        for c, v in enumerate((k, _sv(va) if va is not None else "—", _sv(vb) if vb is not None else "—")):
            it = QTableWidgetItem(v)
            if c and v == "—":
                it.setForeground(QColor(kind_color("dim")))
            t.setItem(i, c, it)
    lay.addWidget(t, 1)
    d.exec()


# =============================================== Інспектор повідомлень ===============================================
class InspectorTab(QWidget):
    """Усі типи повідомлень: кількість, частота, останнє значення; поля обраного; графік вибраних полів."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.types = {}            # type → {"n", "times": deque, "last": Msg-like dict, "src"}
        self.plot_keys = []        # [(type, field)]
        self.hist = {}             # (type, field) → deque[(t, v)]
        self._row = {}
        self._dirty = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        sp = QSplitter(Qt.Orientation.Vertical)
        top = QSplitter()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([_T("Тип"), _T("Кількість"), _T("Гц"), _T("Останнє")])
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._show_fields)
        top.addWidget(self.table)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        self.fields = QTreeWidget()
        self.fields.setHeaderLabels([_T("Поле"), _T("Значення")])
        self.fields.setFont(mono_font())
        self.fields.itemDoubleClicked.connect(self._add_plot)
        rl.addWidget(self.fields, 1)
        r = QHBoxLayout()
        r.addWidget(QLabel(_T("Частота, Гц")))
        self.rate = QDoubleSpinBox()
        self.rate.setRange(0, 200)
        self.rate.setValue(10)
        self.rate.setToolTip(_T("MAV_CMD_SET_MESSAGE_INTERVAL: 0 — вимкнути повідомлення"))
        r.addWidget(self.rate)
        b = PushButton(_T("Задати для типу"))
        b.clicked.connect(self._set_rate)
        r.addWidget(b)
        rl.addLayout(r)
        top.addWidget(right)
        top.setSizes([600, 400])
        sp.addWidget(top)
        bot = QWidget()
        bl = QVBoxLayout(bot)
        bl.setContentsMargins(0, 4, 0, 0)
        r = QHBoxLayout()
        self.plot_lbl = CaptionLabel(_T("Подвійний клік по числовому полю — додати на графік (до 8 рядів, останні 60 с)"))
        set_secondary(self.plot_lbl)
        r.addWidget(self.plot_lbl, 1)
        b = PushButton(_T("Очистити графік"))
        b.clicked.connect(self._clear_plot)
        r.addWidget(b)
        bl.addLayout(r)
        self.plot = SeriesPlot()
        bl.addWidget(self.plot, 1)
        sp.addWidget(bot)
        sp.setSizes([420, 260])
        lay.addWidget(sp)

    def clear(self):
        self.types.clear()
        self._row.clear()
        self.table.setRowCount(0)
        self.fields.clear()
        self._clear_plot()

    def _clear_plot(self):
        self.plot_keys.clear()
        self.hist.clear()
        self.plot.set_series([])

    def _account(self, typ, ts, summary, fields, src=""):
        d = self.types.get(typ)
        if d is None:
            d = self.types[typ] = {"n": 0, "times": collections.deque(maxlen=50), "summary": "", "fields": {}, "src": src}
        d["n"] += 1
        d["times"].append(ts)
        d["summary"] = summary
        d["fields"] = fields
        d["src"] = src
        self._dirty = True
        for key in self.plot_keys:
            if key[0] == typ:
                v = _num(fields, key[1])
                if v is not None:
                    h = self.hist.setdefault(key, collections.deque(maxlen=3000))
                    h.append((ts, v))

    def on_msg(self, m):
        self._account(m.type, m.ts or time.time(), m.summary, m.fields, m.src)

    def on_can(self, t):
        f = t["fields"]
        summary = ", ".join(f"{k}={_short(v)}" for k, v in list(f.items())[:6])
        self._account(f"{t['name']} @{t['info'].get('src', 0)}", t["ts"], summary, f, str(t["info"].get("src")))

    def refresh(self):
        if not self._dirty:
            self._plot()
            return
        self._dirty = False
        now = time.time()
        self.table.setSortingEnabled(False)
        for typ in sorted(self.types):
            d = self.types[typ]
            row = self._row.get(typ)
            if row is None:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self._row[typ] = row
                self.table.setItem(row, 0, QTableWidgetItem(typ))
                for c in (1, 2, 3):
                    self.table.setItem(row, c, QTableWidgetItem(""))
            ts = [t for t in d["times"] if now - t < 5]
            hz = (len(ts) - 1) / max(1e-3, ts[-1] - ts[0]) if len(ts) > 1 else 0.0
            self.table.item(row, 1).setText(str(d["n"]))
            self.table.item(row, 2).setText(f"{hz:.1f}" if hz else "—")
            self.table.item(row, 3).setText(str(d["summary"])[:160])
        sel = self.table.currentRow()
        if sel >= 0:
            self._show_fields(update=True)
        self._plot()

    def _sel_type(self):
        r = self.table.currentRow()
        it = self.table.item(r, 0) if r >= 0 else None
        return it.text() if it else None

    def _show_fields(self, update=False):
        typ = self._sel_type()
        d = self.types.get(typ)
        if not d:
            return
        flat = _flat(d["fields"])
        if update and self.fields.topLevelItemCount() == len(flat):
            for i, (k, v) in enumerate(flat):
                self.fields.topLevelItem(i).setText(1, _short(v))
            return
        self.fields.clear()
        for k, v in flat:
            QTreeWidgetItem(self.fields, [k, _short(v)])
        self.fields.resizeColumnToContents(0)

    def _add_plot(self, it, _col):
        typ = self._sel_type()
        key = (typ, it.text(0))
        d = self.types.get(typ)
        if not d or _num(d["fields"], key[1]) is None or key in self.plot_keys:
            return
        self.plot_keys = (self.plot_keys + [key])[-8:]
        self.hist[key] = collections.deque(maxlen=3000)

    def _plot(self):
        if not self.plot_keys:
            return
        now = time.time()
        series = []
        for key in self.plot_keys:
            h = [(t - now, v) for t, v in self.hist.get(key, []) if now - t < 60]
            series.append((f"{key[0]}.{key[1]}", [a for a, _b in h], [b for _a, b in h]))
        cur = self.plot.cur
        self.plot.set_series(series)
        self.plot.cur = cur

    def _set_rate(self):
        typ = self._sel_type()
        if self.page.proto != "mavlink" or not typ:
            self.page.notify.emit(_T("Дрони"), _T("Частоту можна задати лише MAVLink-повідомленням"), "warn")
            return
        if self.page.mav.set_message_rate(typ, self.rate.value()) is None:
            self.page.notify.emit(_T("Дрони"), _TF("Невідомий тип {0}", typ), "warn")


def _flat(d, prefix="", out=None):
    out = [] if out is None else out
    if isinstance(d, dict):
        for k, v in d.items():
            _flat(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(d, (list, tuple)) and len(d) <= 32 and all(isinstance(x, (int, float)) for x in d):
        for i, v in enumerate(d):
            out.append((f"{prefix}[{i}]", v))
    else:
        out.append((prefix, d))
    return out


def _num(fields, path):
    for k, v in _flat(fields):
        if k == path:
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return None


def _short(v):
    if isinstance(v, float):
        return f"{v:.6g}"
    s = str(v)
    return s if len(s) < 120 else s[:117] + "…"

