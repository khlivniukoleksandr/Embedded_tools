"""Головне вікно: бічна навігація + сторінки (Головна, SSH, Serial, ESP32, STM32, Інструменти).

SSH-середовище створюється одразу при запуску й живе весь час, тож моніторинг груп і збір метрик
працюють незалежно від того, який розділ відкрито."""
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton,
                             QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

from core.app_settings import settings
from core.notifier import Notifier
from core.styles import apply_theme
from board_designer.page import BoardDesignerPage
from devices.page import UsbPage
from projects.page import BuildPage
from iot.page import IotPage
from flashers.page import FlashersPage
from debug.page import DebugPage
from buses.page import BusesPage
from firmware.esp32 import Esp32Page
from firmware.stm32 import Stm32Page
from serial_tools.monitor import SerialMonitorPage
from serial_tools.ports import FAMILY_ICON, PortWatcher
from serial_tools.sim.page import SimulatorPage
from serial_tools.tools_page import ToolsPage
from ssh.workspace import SshWorkspace
from .home import HomePage

NAV = [("home", "🏠", "Головна"), ("ssh", "🖥", "SSH & SFTP"), ("serial", "📟", "Serial-монітор"),
       ("esp32", "⚡", "ESP32"), ("stm32", "🔷", "STM32"), ("mcu", "🧷", "Інші МК"), ("debug", "🐞", "Налагодження"), ("buses", "🧵", "Шини"), ("boards", "🧩", "Конструктор плат"),
       ("sim", "🧪", "Симулятор"), ("tools", "🧮", "Інструменти"), ("build", "🛠", "Збірка"),
       ("iot", "📡", "IoT і мережа"), ("usb", "🔌", "USB і доступ")]
APP_TITLE = "Embedded Dev Toolkit"


class NavButton(QPushButton):
    def __init__(self, icon, text):
        super().__init__()
        self.icon_text = icon
        self.label = text
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(40)
        self.set_collapsed(False)

    def set_collapsed(self, c):
        self.setText(self.icon_text if c else f"{self.icon_text}   {self.label}")
        self.setToolTip(self.label if c else "")


class ShellWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.watcher = PortWatcher.instance()
        self.notifier = Notifier(self)
        self.notifier.open_requested.connect(self._from_tray)

        central = QWidget()
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.rail = QFrame()
        self.rail.setObjectName("rail")
        rl = QVBoxLayout(self.rail)
        rl.setContentsMargins(8, 10, 8, 10)
        rl.setSpacing(4)
        self.brand = QLabel()
        self.brand.setStyleSheet("font-weight: 700; padding: 6px 8px 12px 8px;")
        rl.addWidget(self.brand)
        self.nav = {}
        for i, (key, icon, text) in enumerate(NAV):
            b = NavButton(icon, text)
            b.clicked.connect(lambda _=False, k=key: self.go(k))
            rl.addWidget(b)
            self.nav[key] = b
            QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self, activated=lambda k=key: self.go(k))
        rl.addStretch(1)
        self.lbl_ssh = QLabel("")
        self.lbl_serial = QLabel("")
        self.lbl_usb = QLabel("")
        for l in (self.lbl_ssh, self.lbl_serial, self.lbl_usb):
            l.setWordWrap(True)
            l.setStyleSheet("color: gray; font-size: 11px; padding: 0 8px;")
            rl.addWidget(l)
        self.btn_settings = NavButton("⚙️", "Налаштування")
        self.btn_settings.setCheckable(False)
        self.btn_settings.clicked.connect(self.open_settings)
        rl.addWidget(self.btn_settings)
        self.btn_collapse = NavButton("«", "Згорнути панель")
        self.btn_collapse.setCheckable(False)
        self.btn_collapse.clicked.connect(lambda: self.set_collapsed(not self._collapsed))
        rl.addWidget(self.btn_collapse)
        h.addWidget(self.rail)

        self.stack = QStackedWidget()
        h.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        # ---- сторінки ----
        self.ssh = SshWorkspace(notifier=self.notifier)
        self.ssh.activate_requested.connect(lambda: self.go("ssh"))
        self.serial = SerialMonitorPage()
        self.esp = Esp32Page()
        self.stm32 = Stm32Page()
        self.tools = ToolsPage()
        self.boards = BoardDesignerPage()
        self.sim = SimulatorPage()
        self.usb = UsbPage()
        self.build = BuildPage()
        self.iot = IotPage()
        self.mcu = FlashersPage()
        self.debug = DebugPage()
        self.buses = BusesPage()
        self.home = HomePage(self._status)
        self.pages = {"home": self.home, "ssh": self.ssh, "serial": self.serial, "esp32": self.esp,
                      "stm32": self.stm32, "mcu": self.mcu, "debug": self.debug, "buses": self.buses, "boards": self.boards, "sim": self.sim,
                      "tools": self.tools, "build": self.build, "iot": self.iot, "usb": self.usb}
        self._holders = {}
        for key, w in self.pages.items():
            holder = self._scroll_wrap(w) if key != "home" else w
            self._holders[key] = holder
            self.stack.addWidget(holder)

        self.home.open_module.connect(self.go)
        self.home.open_serial.connect(self.open_serial)
        self.home.open_esp.connect(self.open_esp)
        self.home.open_stm32.connect(self.open_stm32)
        for page, fam in ((self.esp, "esp"), (self.stm32, "stm32")):
            page.open_monitor.connect(self.open_serial)
            page.open_designer.connect(lambda f=fam: (self.go("boards"), self.boards.start_for_family(f)))
            page.notify.connect(self.notifier.show_message)
        self.boards.open_monitor.connect(self._designer_monitor)
        self.boards.request_flash.connect(self._designer_flash)
        self.build.request_flash.connect(self._designer_flash)
        self.build.open_monitor.connect(self._designer_monitor)
        self.serial.notify.connect(self.notifier.show_message)
        self.serial.open_simulator.connect(lambda: self.go("sim"))
        self.sim.run_in_monitor.connect(lambda sid: (self.go("serial"), self.serial.start_simulation(sid)))
        self.serial.status_changed.connect(lambda *_: self._update_rail())

        self.watcher.added.connect(self._usb_added)
        self.watcher.removed.connect(self._usb_removed)
        self.watcher.changed.connect(lambda _: self._update_rail())
        self.watcher.usb_changed.connect(lambda _: self._update_rail())
        settings.changed.connect(self._restyle)

        self._collapsed = bool(settings.get("nav_collapsed"))
        self.set_collapsed(self._collapsed)
        self._restyle()
        self._rail_timer = QTimer(self)
        self._rail_timer.setInterval(3000)
        self._rail_timer.timeout.connect(self._update_rail)
        self._rail_timer.start()

        start = settings.get("last_page") if settings.get("remember_last_page") else "home"
        self.go(start if start in self.pages else "home")
        self._update_rail()

    @staticmethod
    def _scroll_wrap(widget):
        """Мінімальний розмір сторінки не розтягує вікно за межі екрана — з'являється прокрутка."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(widget)
        return area

    # ------------------------------ навігація ------------------------------
    def go(self, key):
        if key not in self.pages:
            return
        self.stack.setCurrentWidget(self._holders[key])
        for k, b in self.nav.items():
            b.setChecked(k == key)
        settings.put(last_page=key)
        title = next((t for k, _, t in NAV if k == key), "")
        self.setWindowTitle(f"{title} — {APP_TITLE}" if key != "home" else APP_TITLE)

    def open_serial(self, device, baud=None):
        self.go("serial")
        self.serial.open_port(device, baud)

    def _designer_monitor(self, port, baud, elf):
        if elf:
            try:
                self.serial.crash.set_elf(elf)
            except Exception:
                pass
        if port:
            self.open_serial(port, baud)
        else:
            self.go("serial")

    def _designer_flash(self, family, path):
        import os
        if family.startswith("stm32"):
            self.go("stm32")
            if path:
                self.stm32.file_edit.setText(path)
            return
        self.go("esp32")
        if path and os.path.isdir(path):
            self.esp.import_dir(path)
        elif path:
            self.esp.add_files([path])

    def open_esp(self, device):
        self.go("esp32")
        self.esp.port.set_port(device)
        if not self.esp.busy():
            self.esp.detect()

    def open_stm32(self, device):
        self.go("stm32")
        if not device.startswith("usb:"):
            self.stm32.u_port.set_port(device)
            self.stm32.seg.setCurrentItem("uart")
            self.stm32._switch("uart")
        else:
            info = next((p for p in self.watcher.usb if p.device == device), None)
            key = "dfu" if info and info.pid == 0xDF11 else "swd"
            self.stm32.seg.setCurrentItem(key)
            self.stm32._switch(key)

    def open_settings(self):
        self.ssh.show_settings()

    def _from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.ssh.show_dashboard()

    def set_collapsed(self, c):
        self._collapsed = c
        settings.put(nav_collapsed=c)
        self.rail.setFixedWidth(64 if c else 212)
        for b in list(self.nav.values()) + [self.btn_settings, self.btn_collapse]:
            b.set_collapsed(c)
        self.btn_collapse.icon_text = "»" if c else "«"
        self.btn_collapse.set_collapsed(c)
        self.brand.setText("🧰" if c else "🧰  Dev Toolkit")
        for l in (self.lbl_ssh, self.lbl_serial, self.lbl_usb):
            l.setVisible(not c)

    # ------------------------------ статус ------------------------------
    def _status(self):
        try:
            ssh = self.ssh.summary()
        except Exception:
            ssh = None
        ser = ""
        if self.serial.is_connected():
            w = self.serial.worker
            ser = f"Підключено: {w.describe()}"
        return {"ssh": ssh, "serial": ser, "esp32_busy": self.esp.busy(), "stm32_busy": self.stm32.busy()}

    def _update_rail(self):
        st = self._status()
        ssh = st.get("ssh")
        if ssh:
            mon = "моніторинг ✓" if ssh.get("monitor") else "моніторинг ✗"
            self.lbl_ssh.setText(f"SSH: 🟢 {ssh['online']}  🔴 {ssh['offline']} · {mon}")
        self.lbl_serial.setText("Serial: " + (st["serial"].replace("Підключено: ", "") if st["serial"] else "—"))
        n = len(self.watcher.ports) + len(self.watcher.usb)
        fams = " ".join(FAMILY_ICON.get(p.family, "🔌") for p in self.watcher.ports + self.watcher.usb)
        self.lbl_usb.setText(f"Пристрої: {n} {fams}" if n else "Пристрої: немає")
        if self.serial.is_connected():
            self.nav["serial"].label = "Serial-монітор ●"
        else:
            self.nav["serial"].label = "Serial-монітор"
        self.nav["serial"].set_collapsed(self._collapsed)

    def _usb_added(self, p):
        if settings.get("notify_usb"):
            where = p.device if not p.device.startswith("usb:") else "USB"
            self.notifier.show_message(f"{FAMILY_ICON.get(p.family, '🔌')} Підключено пристрій",
                                       f"{p.chip or p.product or p.description or 'Serial'} — {where}", "info")
        self._update_rail()

    def _usb_removed(self, p):
        if settings.get("notify_usb"):
            where = p.device if not p.device.startswith("usb:") else "USB"
            self.notifier.show_message("Пристрій відключено", f"{p.chip or p.description or 'Serial'} — {where}", "alert")
        self._update_rail()

    def _restyle(self):
        acc = settings.get("accent")
        dark = settings.get("theme") != "light"
        bg = "#151515" if dark else "#e9ecf1"
        fg = "#e5e5e5" if dark else "#1f2937"
        hover = "rgba(255,255,255,0.07)" if dark else "rgba(0,0,0,0.06)"
        checked = "rgba(255,255,255,0.10)" if dark else "#ffffff"
        self.rail.setStyleSheet(
            f"QFrame#rail {{ background: {bg}; border-right: 1px solid rgba(128,128,128,0.22); }}"
            f"QFrame#rail QPushButton {{ text-align: left; padding: 8px 12px; border: none; border-radius: 8px;"
            f" color: {fg}; background: transparent; font-size: 13px; }}"
            f"QFrame#rail QPushButton:hover {{ background: {hover}; }}"
            f"QFrame#rail QPushButton:checked {{ background: {checked}; border-left: 3px solid {acc}; font-weight: 600; }}")

    # ------------------------------ закриття ------------------------------
    def resizeEvent(self, e):
        super().resizeEvent(e)
        try:
            self.notifier.reposition()
        except Exception:
            pass

    def closeEvent(self, event):
        busy = [n for n, p in (("ESP32", self.esp), ("STM32", self.stm32), ("Інші МК", self.mcu), ("Шини", self.buses),
                                         ("Збірка", self.build)) if p.busy()]
        if busy and QMessageBox.question(self, "Вихід", f"Зараз іде операція ({', '.join(busy)}). "
                                         "Перервати й вийти? Прошивка може залишитись неповною.") \
                != QMessageBox.StandardButton.Yes:
            event.ignore()
            return
        for p in (self.esp, self.stm32, self.serial, self.boards, self.sim, self.iot, self.mcu, self.debug, self.buses):
            try:
                p.shutdown()
            except Exception:
                pass
        try:
            self.ssh.shutdown()
        except Exception:
            pass
        self.notifier.shutdown()
        event.accept()
