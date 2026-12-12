"""Головне вікно: бічна навігація + сторінки (Головна, SSH, Serial, ESP32, STM32, Інструменти).

SSH-середовище створюється одразу при запуску й живе весь час, тож моніторинг груп і збір метрик
працюють незалежно від того, який розділ відкрито."""
from core.i18n import _T, _TF
import sys
from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton,
                             QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

from core.app_settings import settings
from core.icons import SECTIONS
from core.ui import kind_color
from core.notifier import Notifier
from core.styles import apply_theme
from board_designer.page import BoardDesignerPage
from devices.page import UsbPage
from cameras.page import CamerasPage
from linux_boards.page import LinuxBoardsPage
from reference.page import ReferencePage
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
from ros_tools.page import Ros2Page
from .home import HomePage

NAV = [(k, ic, t) for _g, items in SECTIONS for k, ic, t, _d, _c in items]
APP_TITLE = "Embedded Dev Toolkit"


class NavButton(QPushButton):
    """Пункт навігації: Fluent-іконка + назва; у згорнутому стані — лише іконка з підказкою."""

    def __init__(self, key, text, fluent_icon=None):
        super().__init__()
        self.key = key
        self.label = text
        self.fluent_icon = fluent_icon
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(36)
        self.setIconSize(QSize(18, 18))
        self.refresh_icon()
        self.set_collapsed(False)

    def refresh_icon(self):
        if self.fluent_icon is not None:
            col = "#e5e5e5" if settings.get("theme") != "light" else "#1f2937"
            self.setIcon(self.fluent_icon.icon(color=QColor(col)))

    def set_collapsed(self, c):
        self.setText("" if c else "  " + self.label.replace("&", "&&"))   # & — інакше Qt робить мнемоніку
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
        rl.setContentsMargins(8, 12, 8, 10)
        rl.setSpacing(2)
        self.brand = QLabel()
        self.brand.setObjectName("brand")
        rl.addWidget(self.brand)
        nav_box = QWidget()
        nav_box.setObjectName("navbox")
        nl = QVBoxLayout(nav_box)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.setSpacing(2)
        self.nav = {}
        self.group_labels = []
        n = 0
        for group, items in SECTIONS:
            if group:
                gl = QLabel(group.upper())
                gl.setObjectName("navgroup")
                nl.addWidget(gl)
                self.group_labels.append(gl)
            for key, ficon, text, _desc, _col in items:
                b = NavButton(key, text, ficon)
                b.clicked.connect(lambda _=False, k=key: self.go(k))
                nl.addWidget(b)
                self.nav[key] = b
                n += 1
                if n <= 9:
                    QShortcut(QKeySequence(f"Ctrl+{n}"), self, activated=lambda k=key: self.go(k))
        nl.addStretch(1)
        nav_scroll = QScrollArea()
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_scroll.setWidget(nav_box)
        rl.addWidget(nav_scroll, 1)
        self.status_box = QFrame()
        self.status_box.setObjectName("railstatus")
        sl = QVBoxLayout(self.status_box)
        sl.setContentsMargins(10, 8, 10, 8)
        sl.setSpacing(3)
        self.lbl_ssh = QLabel("")
        self.lbl_serial = QLabel("")
        self.lbl_usb = QLabel("")
        for l in (self.lbl_ssh, self.lbl_serial, self.lbl_usb):
            l.setWordWrap(True)
            l.setObjectName("railstat")
            sl.addWidget(l)
        rl.addWidget(self.status_box)
        rl.addSpacing(4)
        from qfluentwidgets import FluentIcon as FIF
        self.btn_sessions = NavButton("sessions", _T("Робочі сесії"), FIF.HISTORY)
        self.btn_sessions.setCheckable(False)
        self.btn_sessions.setToolTip(_T("Зберегти або відновити стан роботи: розділ, Serial-порт, ROS 2, SSH-профілі"))
        self.btn_sessions.clicked.connect(self.open_sessions_menu)
        rl.addWidget(self.btn_sessions)
        self.btn_settings = NavButton("settings", _T("Налаштування"), FIF.SETTING)
        self.btn_settings.setCheckable(False)
        self.btn_settings.clicked.connect(self.open_settings)
        rl.addWidget(self.btn_settings)
        self.btn_collapse = NavButton("collapse", _T("Згорнути панель"), FIF.LEFT_ARROW)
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
        self.ssh.serial_requested.connect(lambda prof: (self.go("serial"), self.serial.show_ssh_board(prof)))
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
        self.cameras = CamerasPage()
        self.cameras.notify.connect(self.notifier.show_message)
        self.cameras.open_build_project.connect(lambda folder: (self.go("build"), self.build.add_project(folder)))
        self.linux = LinuxBoardsPage()
        self.linux.notify.connect(self.notifier.show_message)
        self.linux.open_ssh.connect(self._linux_ssh)
        self.linux.open_serial.connect(lambda prof: (self.ssh.reload_sessions(), self.go("serial"),
                                                     self.serial.show_ssh_board(prof)))
        self.linux.open_camera.connect(lambda name, url: (self.go("cameras"), self.cameras.add_stream(name, url)))
        self.iot.open_ssh_host.connect(self._ssh_to_host)
        self.ros2 = Ros2Page()
        self.ros2.t_bridge.attach_serial(self.serial)
        self.reference = ReferencePage()
        self.ros2.t_uros.open_article.connect(lambda aid: (self.go("reference"), self.reference.open_article(aid)))
        self.reference.notify.connect(self.notifier.show_message)
        self.reference.send_to_terminal.connect(self._to_terminal)
        from core import hints
        hints.hub().suggest.connect(self._reference_hint)
        self.ssh.global_palette = self.open_palette
        for seq in ("Ctrl+K", "Ctrl+Shift+K"):
            QShortcut(QKeySequence(seq), self, activated=self.open_palette)
        self.home = HomePage(self._status)
        self.pages = {"home": self.home, "ssh": self.ssh, "serial": self.serial, "esp32": self.esp,
                      "stm32": self.stm32, "mcu": self.mcu, "debug": self.debug, "buses": self.buses, "boards": self.boards, "sim": self.sim,
                      "tools": self.tools, "build": self.build, "iot": self.iot, "usb": self.usb,
                      "cameras": self.cameras, "linux": self.linux, "ros2": self.ros2,
                      "reference": self.reference}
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
        from shell import work_sessions
        self.sessions_menu = work_sessions.SessionsMenu(self)
        work_sessions.restore_last_on_start(self)
        self._upd = None
        QTimer.singleShot(6000, self._auto_update_check)

    @staticmethod
    def _scroll_wrap(widget):
        """Мінімальний розмір сторінки не розтягує вікно за межі екрана — з'являється прокрутка."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(widget)
        return area

    # ------------------------------ навігація ------------------------------
    def _linux_ssh(self, name):
        self.ssh.reload_sessions()
        self.go("ssh")
        self.ssh.connect_profile(name)

    def _ssh_to_host(self, host, name=""):
        """Знайдений у мережі пристрій → наявний профіль з цією адресою або новий профіль."""
        from ssh import profiles_io
        self.ssh.reload_sessions()
        existing = next((n for n, p in profiles_io.load_profiles().items() if p.get("host") == host), None)
        self.go("ssh")
        if existing is None:
            existing = self.ssh.sidebar.new_profile({"host": host, "port": 22, "group": _T("Мережа")})
        if existing:
            self.ssh.reload_sessions()
            self.ssh.connect_profile(existing)

    def _to_terminal(self, cmd, run):
        """Команда з довідника → поточна SSH-вкладка (вставити або одразу виконати)."""
        page = self.ssh._current_page()
        if page is None or not page.terminal_ready():
            self.notifier.show_message(_T("Довідник"), _T("Немає відкритої SSH-сесії: спочатку підключіться в розділі SSH. "
                                                         "Команду скопійовано в буфер."), "warn")
            from core.ui import copy_text
            copy_text(cmd)
            return
        self.go("ssh")
        page.terminal_insert(cmd, run)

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

    # ------------------------------ оновлення ------------------------------
    def _auto_update_check(self):
        """Щоразу після запуску (і далі раз на добу, якщо програма довго відкрита) — тихий запит до GitHub."""
        import os
        from core.updates import CHECK_EVERY_S
        if os.environ.get("EDT_NO_UPDATE_CHECK"):
            return
        if getattr(self, "_upd_timer", None) is None:
            self._upd_timer = QTimer(self)
            self._upd_timer.setInterval(CHECK_EVERY_S * 1000)
            self._upd_timer.timeout.connect(self._auto_update_check)
            self._upd_timer.start()
        if settings.get("check_updates"):
            settings.put(last_update_check=__import__("time").time())
            self.check_updates(manual=False)

    def check_updates(self, manual=True):
        from core.updates import UpdateChecker
        if self._upd is not None and self._upd.isRunning():
            return
        self._upd = UpdateChecker(self)
        self._upd.found.connect(lambda *a, m=manual: self._on_update(*a, manual=m))
        if manual:
            self._upd.checked.connect(lambda msg: self.notifier.show_message(_T("Оновлення"), msg, "info"))
        self._upd.start()

    def _reference_hint(self, url, title, why):
        """Типова помилка в лозі → плашка з посиланням на майстер / статтю довідника."""
        if not settings.get("context_hints") or self.stack.currentWidget() is self._holders.get("reference"):
            return
        from qfluentwidgets import InfoBar, InfoBarIcon, InfoBarPosition, PushButton
        old = getattr(self, "_hint_bar", None)
        try:
            if old is not None:
                old.close()
        except RuntimeError:
            pass
        bar = InfoBar(InfoBarIcon.INFORMATION, "💡 " + _T("Схоже на відому проблему"), f"{why}. {title}",
                      orient=Qt.Orientation.Horizontal, isClosable=True, duration=20000,
                      position=InfoBarPosition.BOTTOM_RIGHT, parent=self)
        b = PushButton(_T("📖 Відкрити"))
        b.clicked.connect(lambda: (bar.close(), self.go("reference"), self.reference.open_url(url)))
        bar.addWidget(b)
        self._hint_bar = bar
        bar.show()

    def _on_update(self, version, page, fname, url, notes, manual=False):
        if not manual and version == settings.get("skipped_version"):
            return
        if not version.startswith("nightly") and not getattr(self, "_offered", None) == version:
            self._offered = version          # стабільний реліз — питаємо одразу діалогом, а не плашкою в куті
            self._offer_stable_update(version, page, url, notes)
            return
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        from qfluentwidgets import InfoBar, InfoBarIcon, InfoBarPosition, PrimaryPushButton, PushButton
        from core.version import version_label
        bar = InfoBar(InfoBarIcon.INFORMATION, _TF('Доступна версія {0}', version), _TF('у вас {0}', version_label()),
                      orient=Qt.Orientation.Horizontal, isClosable=True, duration=-1,
                      position=InfoBarPosition.BOTTOM_RIGHT, parent=self)
        if fname:
            bar.setToolTip(fname)
        from core import self_update as su
        rel = getattr(self._upd, "release", None) or {}
        kind = su.install_kind()
        if su.supported(kind) and su.pick_asset(rel.get("assets"), kind):
            u = PrimaryPushButton(_T("⬆ Оновити зараз"))
            u.clicked.connect(lambda: (bar.close(), self._self_update(version, rel)))
            bar.addWidget(u)
        b = PushButton(_T("Завантажити") if url else _T("Відкрити реліз"))
        b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url or page)))
        bar.addWidget(b)
        if url:
            n = PushButton(_T("Що нового"))
            n.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(page)))
            bar.addWidget(n)
        s = PushButton(_T("Пропустити версію"))
        s.clicked.connect(lambda: (settings.put(skipped_version=version), bar.close()))
        bar.addWidget(s)
        bar.show()

    def _offer_stable_update(self, version, page, url, notes):
        """Вийшла нова стабільна версія: «Оновити зараз» (в один клік, якщо цей вид встановлення вміє) / «Пізніше» /
        «Пропустити цю версію». Нотатки релізу — під кнопкою «Показати деталі»."""
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        from core import self_update as su
        from core.version import version_label
        rel = getattr(self._upd, "release", None) or {}
        kind = su.install_kind()
        one_click = su.supported(kind) and bool(su.pick_asset(rel.get("assets"), kind))
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(_T("Оновлення"))
        box.setText(_TF('Вийшла нова стабільна версія {0}.', version))
        box.setInformativeText(_TF('У вас {0}. Оновити зараз?', version_label()))
        if notes.strip():
            box.setDetailedText(notes)
        b_now = box.addButton(_T("⬆ Оновити зараз") if one_click else (_T("Завантажити") if url else _T("Відкрити реліз")),
                              QMessageBox.ButtonRole.AcceptRole)
        box.addButton(_T("Пізніше"), QMessageBox.ButtonRole.RejectRole)
        b_skip = box.addButton(_T("Пропустити цю версію"), QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(b_now)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_now:
            if one_click:
                self._self_update(version, rel)
            else:
                QDesktopServices.openUrl(QUrl(url or page))
        elif clicked is b_skip:
            settings.put(skipped_version=version)

    def open_palette(self):
        from shell.command_palette import build_entries
        from ssh.quick_switcher import QuickSwitcher
        dlg = QuickSwitcher(self, build_entries(self),
                            _T("Пошук по всій програмі: розділ, дія, профіль SSH, порт, контейнер, стаття…"))
        dlg.exec()

    def _self_update(self, version, release):
        from core.update_dialog import UpdateDialog
        dlg = UpdateDialog(version, release, self)
        dlg.restart_requested.connect(self._restart_after_update)
        dlg.exec()

    def _restart_after_update(self, how, what):
        from core import self_update as su
        self._pending_restart = su.final_command(how, what)
        self.close()

    def open_sessions_menu(self):
        from PyQt6.QtCore import QPoint
        b = self.btn_sessions
        self.sessions_menu.exec(b.mapToGlobal(QPoint(b.width(), 0)))

    def open_settings(self):
        self.ssh.show_settings()

    def _from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.ssh.show_dashboard()

    def set_collapsed(self, c):
        from qfluentwidgets import FluentIcon as FIF
        self._collapsed = c
        settings.put(nav_collapsed=c)
        self.rail.setFixedWidth(60 if c else 224)
        for b in list(self.nav.values()) + [self.btn_settings, self.btn_collapse]:
            b.set_collapsed(c)
        self.btn_collapse.fluent_icon = FIF.RIGHT_ARROW if c else FIF.LEFT_ARROW
        self.btn_collapse.refresh_icon()
        self.brand.setText("<b>EDT</b>" if c else "<span style='font-size:15px; font-weight:700'>Dev Toolkit</span>"
                           "<br><span style='color:gray; font-size:11px'>embedded workbench</span>")
        for gl in self.group_labels:
            gl.setVisible(not c)
        self.status_box.setVisible(not c)

    # ------------------------------ статус ------------------------------
    def _status(self):
        try:
            ssh = self.ssh.summary()
        except Exception:
            ssh = None
        ser = ""
        if self.serial.is_connected():
            w = self.serial.worker
            ser = _TF('Підключено: {0}', w.describe())
        return {"ssh": ssh, "serial": ser, "esp32_busy": self.esp.busy(), "stm32_busy": self.stm32.busy()}

    def _update_rail(self):
        st = self._status()
        ssh = st.get("ssh")
        if ssh:
            mon = _T("моніторинг увімк.") if ssh.get("monitor") else _T("моніторинг вимк.")
            ok, bad = kind_color("ok"), kind_color("err")
            self.lbl_ssh.setText(f"SSH  <span style='color:{ok}'>●</span> {ssh['online']}  "
                                 f"<span style='color:{bad}'>●</span> {ssh['offline']}  · {mon}")
        self.lbl_serial.setText("Serial  " + (st["serial"].replace(_T("Підключено: "), "") if st["serial"] else "—"))
        n = len(self.watcher.ports) + len(self.watcher.usb)
        self.lbl_usb.setText(_TF('Пристрої  {0}', n) if n else _T("Пристрої  немає"))
        self.nav["serial"].label = _T("Serial-монітор  ●") if self.serial.is_connected() else _T("Serial-монітор")
        self.nav["serial"].set_collapsed(self._collapsed)

    def _usb_added(self, p):
        if settings.get("notify_usb"):
            where = p.device if not p.device.startswith("usb:") else "USB"
            self.notifier.show_message(_TF('{0} Підключено пристрій', FAMILY_ICON.get(p.family, '🔌')),
                                       f"{p.chip or p.product or p.description or 'Serial'} — {where}", "info")
        self._update_rail()

    def _usb_removed(self, p):
        if settings.get("notify_usb"):
            where = p.device if not p.device.startswith("usb:") else "USB"
            self.notifier.show_message(_T("Пристрій відключено"), f"{p.chip or p.description or 'Serial'} — {where}", "alert")
        self._update_rail()

    def _restyle(self):
        acc = settings.get("accent")
        dark = settings.get("theme") != "light"
        bg = "#141414" if dark else "#eef1f5"
        fg = "#e5e5e5" if dark else "#1f2937"
        sub = "#8b8b8b" if dark else "#6b7280"
        hover = "rgba(255,255,255,0.06)" if dark else "rgba(0,0,0,0.05)"
        checked = "rgba(255,255,255,0.09)" if dark else "#ffffff"
        card = "rgba(255,255,255,0.04)" if dark else "rgba(255,255,255,0.7)"
        self.rail.setStyleSheet(
            f"QFrame#rail {{ background: {bg}; border-right: 1px solid rgba(128,128,128,0.18); }}"
            f"QFrame#rail QScrollArea, QWidget#navbox {{ background: transparent; }}"
            f"QLabel#brand {{ color: {fg}; padding: 4px 10px 12px 10px; }}"
            f"QLabel#navgroup {{ color: {sub}; font-size: 10px; font-weight: 700; letter-spacing: 1px;"
            f" padding: 12px 12px 4px 12px; }}"
            f"QFrame#rail QPushButton {{ text-align: left; padding: 7px 10px; border: none; border-radius: 7px;"
            f" color: {fg}; background: transparent; font-size: 13px; }}"
            f"QFrame#rail QPushButton:hover {{ background: {hover}; }}"
            f"QFrame#rail QPushButton:checked {{ background: {checked}; border-left: 3px solid {acc};"
            f" padding-left: 7px; font-weight: 600; }}"
            f"QFrame#railstatus {{ background: {card}; border: 1px solid rgba(128,128,128,0.16);"
            f" border-radius: 9px; }}"
            f"QLabel#railstat {{ color: {sub}; font-size: 11px; background: transparent; }}")
        for b in list(self.nav.values()) + [self.btn_settings, self.btn_collapse]:
            b.refresh_icon()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        try:
            self.notifier.reposition()
        except Exception:
            pass

    def closeEvent(self, event):
        busy = [n for n, p in (("ESP32", self.esp), ("STM32", self.stm32), (_T("Інші МК"), self.mcu), (_T("Шини"), self.buses),
                                         (_T("Збірка"), self.build), ("Luckfox", self.linux)) if p.busy()]
        if self.cameras.recording():
            busy.append(_T("запис з камери"))
        if busy and QMessageBox.question(self, _T("Вихід"), _TF('Зараз іде операція ({0}). Перервати й вийти? Прошивка може залишитись неповною.', ', '.join(busy))) \
                != QMessageBox.StandardButton.Yes:
            event.ignore()
            return
        from shell import work_sessions
        work_sessions.save_last(self)
        for p in (self.esp, self.stm32, self.serial, self.boards, self.sim, self.iot, self.mcu, self.debug, self.buses,
                  self.cameras, self.linux, self.reference, self.ros2):
            try:
                p.shutdown()
            except Exception:
                pass
        try:
            self.ssh.shutdown()
        except Exception:
            pass
        self.notifier.shutdown()
        try:
            from core import hints
            hints.hub().suggest.disconnect(self._reference_hint)
        except (TypeError, RuntimeError):
            pass
        cmd = getattr(self, "_pending_restart", None)
        if cmd:
            try:
                from core import self_update as su
                su.launch_detached(cmd)
            except Exception as e:
                sys.stderr.write(f"update restart failed: {e}\n")
        event.accept()
