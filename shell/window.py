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
from serial_tools.ports import FAMILY_ICON, PortWatcher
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
        # Усі розділи, крім головної, створюються при першому відкритті або першому зверненні (self.ssh, self.ros2…).
        # SSH з увімкненим фоновим моніторингом будується одразу після показу вікна — щоб сповіщення працювали.
        from core import hints
        hints.hub().suggest.connect(self._reference_hint)
        for seq in ("Ctrl+K", "Ctrl+Shift+K"):
            QShortcut(QKeySequence(seq), self, activated=self.open_palette)
        self.home = HomePage(self._status)
        self.pages = LazyPages(self, {"home": self.home})
        self._holders = {}
        for key in PAGE_ATTR:
            if key == "home":
                holder = self.home
            else:
                holder = QWidget()
                hl = QVBoxLayout(holder)
                hl.setContentsMargins(0, 0, 0, 0)
                if key in self.pages.built_keys():
                    hl.addWidget(self._scroll_wrap(self.pages[key]))
            self._holders[key] = holder
            self.stack.addWidget(holder)

        self.home.open_module.connect(self.go)
        self.home.open_serial.connect(self.open_serial)
        self.home.open_esp.connect(self.open_esp)
        self.home.open_stm32.connect(self.open_stm32)

        self.watcher.added.connect(self._usb_added)
        self.watcher.removed.connect(self._usb_removed)
        # метод, а не lambda: PyQt від'єднає його, коли об'єкт знищать (PortWatcher — глобальний)
        self.watcher.changed.connect(self._on_ports_changed)
        self.watcher.usb_changed.connect(self._on_ports_changed)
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
        if settings.get("monitor_enabled"):
            QTimer.singleShot(1500, lambda: self.pages.ensure("ssh"))

    def __getattr__(self, name):
        # self.ros2, self.tools… — сторінка створюється при першому зверненні
        key = ATTR_PAGE.get(name)
        pages = self.__dict__.get("pages")
        if key is None or pages is None:
            raise AttributeError(name)
        return pages.ensure(key)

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
        self.pages.ensure(key)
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
        built = self.pages.built_keys() if hasattr(self, "pages") else ()
        ssh = None
        if "ssh" in built:
            try:
                ssh = self.ssh.summary()
            except Exception:
                ssh = None
        ser = ""
        if "serial" in built and self.serial.is_connected():
            w = self.serial.worker
            ser = _TF('Підключено: {0}', w.describe())
        return {"ssh": ssh, "serial": ser, "esp32_busy": "esp32" in built and self.esp.busy(),
                "stm32_busy": "stm32" in built and self.stm32.busy()}

    def _serial_status_changed(self, *_):
        self._update_rail()

    def _on_ports_changed(self, *_):
        self._update_rail()

    def _update_rail(self):
        st = self._status()
        ssh = st.get("ssh")
        if ssh:
            mon = _T("моніторинг увімк.") if ssh.get("monitor") else _T("моніторинг вимк.")
            ok, bad = kind_color("ok"), kind_color("err")
            self.lbl_ssh.setText(f"SSH  <span style='color:{ok}'>●</span> {ssh['online']}  "
                                 f"<span style='color:{bad}'>●</span> {ssh['offline']}  · {mon}")
        else:
            self.lbl_ssh.setText(_T("SSH  —"))
        self.lbl_serial.setText("Serial  " + (st["serial"].replace(_T("Підключено: "), "") if st["serial"] else "—"))
        n = len(self.watcher.ports) + len(self.watcher.usb)
        self.lbl_usb.setText(_TF('Пристрої  {0}', n) if n else _T("Пристрої  немає"))
        self.nav["serial"].label = _T("Serial-монітор  ●") if st["serial"] else _T("Serial-монітор")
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
        built = self.pages.built_keys()
        busy = [n for n, k in (("ESP32", "esp32"), ("STM32", "stm32"), (_T("Інші МК"), "mcu"), (_T("Шини"), "buses"),
                               (_T("Збірка"), "build"), ("Luckfox", "linux"), (_T("Дрони"), "drones"))
                if k in built and self.pages[k].busy()]
        if "cameras" in built and self.cameras.recording():
            busy.append(_T("запис з камери"))
        if busy and QMessageBox.question(self, _T("Вихід"), _TF('Зараз іде операція ({0}). Перервати й вийти? Прошивка може залишитись неповною.', ', '.join(busy))) \
                != QMessageBox.StandardButton.Yes:
            event.ignore()
            return
        from shell import work_sessions
        work_sessions.save_last(self)
        for key in self.pages.built_keys():
            p = self.pages[key]
            if key in ("home", "ssh") or not hasattr(p, "shutdown"):
                continue
            try:
                p.shutdown()
            except Exception:
                pass
        if "ssh" in built:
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


# ключ розділу → атрибут вікна
PAGE_ATTR = {"home": "home", "ssh": "ssh", "serial": "serial", "ros2": "ros2", "iot": "iot", "esp32": "esp",
             "stm32": "stm32", "mcu": "mcu", "linux": "linux", "debug": "debug", "buses": "buses", "usb": "usb",
             "cameras": "cameras", "drones": "drones", "build": "build", "boards": "boards", "sim": "sim",
             "tools": "tools", "reference": "reference"}
ATTR_PAGE = {v: k for k, v in PAGE_ATTR.items()}


def _make_page(win, key):
    """Створити сторінку й під'єднати її сигнали. Викликається один раз — при першому відкритті розділу."""
    n = win.notifier.show_message
    if key == "ssh":
        from ssh.workspace import SshWorkspace
        page = SshWorkspace(notifier=win.notifier)
        page.activate_requested.connect(lambda: win.go("ssh"))
        page.serial_requested.connect(lambda prof: (win.go("serial"), win.serial.show_ssh_board(prof)))
        page.global_palette = win.open_palette
        return page
    if key == "serial":
        from serial_tools.monitor import SerialMonitorPage
        page = SerialMonitorPage()
        page.notify.connect(n)
        page.open_simulator.connect(lambda: win.go("sim"))
        page.status_changed.connect(win._serial_status_changed)
        return page
    if key == "esp32" or key == "stm32":
        if key == "esp32":
            from firmware.esp32 import Esp32Page
            page, fam = Esp32Page(), "esp"
        else:
            from firmware.stm32 import Stm32Page
            page, fam = Stm32Page(), "stm32"
        page.open_monitor.connect(win.open_serial)
        page.open_designer.connect(lambda f=fam: (win.go("boards"), win.boards.start_for_family(f)))
        page.notify.connect(n)
        return page
    if key == "tools":
        from serial_tools.tools_page import ToolsPage
        return ToolsPage()
    if key == "boards":
        from board_designer.page import BoardDesignerPage
        page = BoardDesignerPage()
        page.open_monitor.connect(win._designer_monitor)
        page.request_flash.connect(win._designer_flash)
        return page
    if key == "sim":
        from serial_tools.sim.page import SimulatorPage
        page = SimulatorPage()
        page.run_in_monitor.connect(lambda sid: (win.go("serial"), win.serial.start_simulation(sid)))
        return page
    if key == "usb":
        from devices.page import UsbPage
        return UsbPage()
    if key == "build":
        from projects.page import BuildPage
        page = BuildPage()
        page.request_flash.connect(win._designer_flash)
        page.open_monitor.connect(win._designer_monitor)
        return page
    if key == "iot":
        from iot.page import IotPage
        page = IotPage()
        page.open_ssh_host.connect(win._ssh_to_host)
        return page
    if key == "mcu":
        from flashers.page import FlashersPage
        return FlashersPage()
    if key == "debug":
        from debug.page import DebugPage
        return DebugPage()
    if key == "buses":
        from buses.page import BusesPage
        return BusesPage()
    if key == "cameras":
        from cameras.page import CamerasPage
        page = CamerasPage()
        page.notify.connect(n)
        page.open_build_project.connect(lambda folder: (win.go("build"), win.build.add_project(folder)))
        return page
    if key == "linux":
        from linux_boards.page import LinuxBoardsPage
        page = LinuxBoardsPage()
        page.notify.connect(n)
        page.open_ssh.connect(win._linux_ssh)
        page.open_serial.connect(lambda prof: (win.ssh.reload_sessions(), win.go("serial"), win.serial.show_ssh_board(prof)))
        page.open_camera.connect(lambda name, url: (win.go("cameras"), win.cameras.add_stream(name, url)))
        return page
    if key == "ros2":
        from ros_tools.page import Ros2Page
        page = Ros2Page()
        page.t_bridge.attach_serial(win.serial)
        page.t_uros.open_article.connect(lambda aid: (win.go("reference"), win.reference.open_article(aid)))
        return page
    if key == "reference":
        from reference.page import ReferencePage
        page = ReferencePage()
        page.notify.connect(n)
        page.send_to_terminal.connect(win._to_terminal)
        return page
    if key == "drones":
        from drones.page import DronesPage
        page = DronesPage()
        page.notify.connect(n)
        page.open_article.connect(lambda aid: (win.go("reference"), win.reference.open_article(aid)))
        page.open_ros2.connect(lambda prof: _open_ros2_profile(win, prof))
        return page
    raise KeyError(key)


def _open_ros2_profile(win, profile):
    """«Дрони» → ROS 2 → вкладка micro-ROS з профілем PX4 / ArduPilot."""
    win.go("ros2")
    page = win.ros2
    page.t_uros.set_profile(profile)
    page.tabs.setCurrentWidget(page.t_uros)


class LazyPages(dict):
    """Словник сторінок: ключі — усі розділи, значення створюються при першому зверненні."""

    def __init__(self, win, ready):
        super().__init__(ready)
        self._win = win

    def __contains__(self, key):
        return key in PAGE_ATTR

    def __iter__(self):
        return iter(PAGE_ATTR)

    def keys(self):
        return list(PAGE_ATTR)

    def built_keys(self):
        return [k for k in PAGE_ATTR if dict.__contains__(self, k)]

    def is_built(self, key):
        return dict.__contains__(self, key)

    def __getitem__(self, key):
        return self.ensure(key)

    def get(self, key, default=None):
        return self.ensure(key) if key in PAGE_ATTR else default

    def ensure(self, key):
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        win = self._win
        page = _make_page(win, key)
        dict.__setitem__(self, key, page)
        setattr(win, PAGE_ATTR[key], page)
        holder = getattr(win, "_holders", {}).get(key)
        if holder is not None and holder.layout() is not None and holder.layout().count() == 0:
            holder.layout().addWidget(win._scroll_wrap(page))
        try:
            from shell import command_palette
            command_palette.remember_tabs(key, page)
        except Exception:
            pass
        return page
