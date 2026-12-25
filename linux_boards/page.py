"""Розділ «Linux-плати»: Luckfox Pico (RV1103/RV1106) — підключення по USB-кабелю без драйверів і утиліт,
перше налаштування (час, SSH, пароль, ключ, telnet), піни luckfox-config, мережа, прошивка, консоль і файли."""
from core.i18n import _T, _TF
import os
import platform
import tempfile
import time

from PyQt6.QtCore import QProcess, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                             QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QProgressBar, QScrollArea,
                             QSizePolicy, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, BodyLabel, CaptionLabel, CheckBox, LineEdit, PasswordLineEdit,
                            PrimaryPushButton, PushButton)

from cameras.view import Jobs
from core.app_settings import settings
from core.ui import (Card, EmptyState, LogView, PageHeader, StatusBadge, is_dark, kind_color, mono_font,
                     set_secondary)
from core.widgets import HistoryLineEdit
from . import flash as fl
from . import hostnet
from . import luckfox as L
from .link import AdbLink, LinkError, SshLink, check

LEVEL_KIND = {"err": "err", "warn": "warn", "info": "info", "ok": "ok"}
LEVEL_ICON = {"err": "⛔", "warn": "⚠️", "info": "ℹ️", "ok": "✅"}
LEVEL_TEXT = {"err": _T("Важливо"), "warn": _T("Увага"), "info": _T("Порада"), "ok": _T("Гаразд")}


def _wrap(widget):
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setFrameShape(QFrame.Shape.NoFrame)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sc.setWidget(widget)
    return sc


def _row(*widgets, stretch=True):
    h = QHBoxLayout()
    h.setSpacing(8)
    for w in widgets:
        if isinstance(w, int):
            h.addSpacing(w)
        else:
            h.addWidget(w)
    if stretch:
        h.addStretch(1)
    return h


def _note(text):
    l = set_secondary(BodyLabel(text))
    l.setWordWrap(True)
    l.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return l


class LinuxBoardsPage(QWidget):
    notify = pyqtSignal(str, str, str)
    open_ssh = pyqtSignal(str)            # профіль SSH → розділ SSH, підключитись
    open_serial = pyqtSignal(str)         # профіль SSH → Serial-монітор, порти плати
    open_camera = pyqtSignal(str, str)    # назва, rtsp-адреса → «Камери»

    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs = Jobs()
        self.link = None
        self.info = {}
        self.pins = ("", [], {})
        self.devices = []
        self.proc = None
        self._busy = False
        self._auto_tried = set()
        self._flash_dev_seen = False
        self._flow = None          # «прошити й налаштувати»: wait_loader → flashing → wait_boot
        self._flow_src = ""
        self._flow_token = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        root.addWidget(PageHeader("🐧", _T("Linux-плати"),
                                  _T("Luckfox Pico (RV1103 / RV1106): підключення USB-кабелем без драйверів, "
                                     "перше налаштування, піни, мережа, прошивка")))
        root.addWidget(self._build_connection())
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(_wrap(self._build_overview()), _T("Огляд"))
        self.tabs.addTab(_wrap(self._build_setup()), _T("Перше налаштування"))
        self.tabs.addTab(_wrap(self._build_pins()), _T("Піни й інтерфейси"))
        self.tabs.addTab(_wrap(self._build_network()), _T("Мережа"))
        self.tabs.addTab(_wrap(self._build_flash()), _T("Прошивка"))
        self.tabs.addTab(self._build_console(), _T("Консоль і файли"))
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.tabs)
        self.log = LogView(max_lines=3000)
        self.log.setMinimumHeight(70)
        self.log.setPlaceholderText(_T("Тут з'явиться журнал: підключення, команди на платі, прошивка…"))
        split.addWidget(self.log)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        split.setSizes([620, 110])
        # бажана висота тіла не роздуває сторінку (інакше на 1366×768 з'являється прокрутка) — лише мінімум
        split.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        split.setMinimumHeight(320)
        root.addWidget(split, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.scan_usb)
        self._set_connected(False)
        self.reload_profiles()

    # ================================================================ підключення
    def _build_connection(self):
        card = Card()
        top = QHBoxLayout()
        top.setSpacing(8)
        self.cmb_via = QComboBox()
        self.cmb_via.setMinimumWidth(230)
        self.cmb_via.currentIndexChanged.connect(self._via_changed)
        self.ed_host = LineEdit()
        self.ed_host.setText(settings.get("lf_adb_host") or L.USB_IP)
        self.ed_host.setFixedWidth(150)
        self.ed_host.setToolTip(_T("Адреса плати для ADB (USB-мережа — 172.32.0.93)"))
        self.btn_connect = PrimaryPushButton(_T("Підключити"))
        self.btn_connect.clicked.connect(self.toggle_connect)
        self.btn_refresh = PushButton(FIF.SYNC, _T("Оновити"))
        self.btn_refresh.clicked.connect(self.refresh)
        self.chip = StatusBadge(_T("не підключено"), "neutral")
        top.addWidget(BodyLabel(_T("Через:")))
        top.addWidget(self.cmb_via)
        top.addWidget(self.ed_host)
        top.addWidget(self.btn_connect)
        top.addWidget(self.btn_refresh)
        top.addWidget(self.chip)
        top.addStretch(1)
        b = PushButton(FIF.VIEW, _T("Документація"))
        b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(L.DOCS)))
        top.addWidget(b)
        card.body.addLayout(top)
        self.lbl_usb = QLabel()
        self.lbl_usb.setWordWrap(True)
        self.lbl_usb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_hostnet = PushButton(FIF.SETTING, _T("Налаштувати мережу ПК"))
        self.btn_hostnet.clicked.connect(self.setup_hostnet)
        self.btn_hostnet.hide()
        h = QHBoxLayout()
        h.addWidget(self.lbl_usb, 1)
        h.addWidget(self.btn_hostnet)
        card.body.addLayout(h)
        return card

    def reload_profiles(self):
        cur = self.cmb_via.currentData()
        self.cmb_via.blockSignals(True)
        self.cmb_via.clear()
        self.cmb_via.addItem(FIF.CONNECT.qicon(), _T("USB-кабель / мережа (ADB)"), "adb")
        try:
            from ssh import profiles_io
            for name in sorted(profiles_io.load_profiles()):
                self.cmb_via.addItem(FIF.COMMAND_PROMPT.qicon(), f"SSH: {name}", "ssh:" + name)
        except Exception:
            pass
        i = self.cmb_via.findData(cur or settings.get("lf_via") or "adb")
        self.cmb_via.setCurrentIndex(max(0, i))
        self.cmb_via.blockSignals(False)
        self._via_changed()

    def _via_changed(self):
        self.ed_host.setVisible(self.cmb_via.currentData() == "adb")

    def toggle_connect(self):
        if self.link:
            self.disconnect_board()
        else:
            self.connect_board()

    def connect_board(self):
        via = self.cmb_via.currentData() or "adb"
        settings.put(lf_via=via)
        if via == "adb":
            host = self.ed_host.text().strip() or L.USB_IP
            settings.put(lf_adb_host=host)
            self.link = AdbLink(host)
        else:
            self.link = SshLink(via[4:])
        self._log(_TF('Підключення: {0}…', self.link.label), "sys")
        self.chip.set(_T("підключення…"), "warn")
        self.refresh()

    def disconnect_board(self):
        if self.link:
            link = self.link
            self.jobs.run(link.close)
        self.link = None
        self.info = {}
        self._set_connected(False)

    def _set_connected(self, on):
        self.btn_connect.setText(_T("Відключити") if on else _T("Підключити"))
        self.btn_refresh.setEnabled(on)
        for w in self._board_widgets():
            w.setEnabled(on)
        if not on:
            self.chip.set(_T("не підключено"), "dim")
            self.lbl_model.setText(_T("Плата не підключена"))
            self._fill_overview()

    def _board_widgets(self):
        return [getattr(self, n) for n in ("box_setup", "box_pins", "box_net", "box_console", "btn_loader")
                if hasattr(self, n)]

    # ---------------------------------------------------------------- USB (бік ПК)
    def showEvent(self, e):
        super().showEvent(e)
        self.scan_usb()
        self.timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        if not self.proc and not self._flow:
            self.timer.stop()

    def scan_usb(self):
        if platform.system() != "Linux":
            self.lbl_usb.setText(_T("Плату видно як мережевий адаптер «Remote NDIS». ") + hostnet.manual_hint())
            return
        self.devices = hostnet.scan_rockchip()
        run = [d for d in self.devices if d.mode == "run"]
        flash = [d for d in self.devices if d.mode == "flash"]
        lines, need_net = [], None
        for d in flash:
            lines.append("🟠 " + d.title)
        for d in run:
            for iface in d.net:
                addrs = hostnet.iface_addresses(iface)
                if hostnet.same_subnet(addrs):
                    lines.append(_TF('🟢 Luckfox по USB: {0} ({1}) → плата {2}', iface, ', '.join(addrs), L.USB_IP))
                else:
                    need_net = iface
                    lines.append(_TF('🟡 Luckfox по USB: {0}, але в ПК немає адреси 172.32.0.x — плата недоступна', iface))
            if not d.net:
                lines.append("🟢 " + d.title)
        if not self.devices:
            lines.append(_T("USB: плату Rockchip не знайдено. Підключіть Luckfox кабелем USB-C (порт даних)."))
        self.lbl_usb.setText("\n".join(lines))
        self.btn_hostnet.setVisible(bool(need_net))
        self._need_net = need_net
        if need_net and need_net not in self._auto_tried and hostnet.nm_profile_exists():
            # профіль уже створено раніше з дозволу користувача — просто вмикаємо його на новому інтерфейсі
            self._auto_tried.add(need_net)
            self.jobs.run(hostnet.activate_profile, need_net,
                          ok=lambda ok, i=need_net: self._log(_TF('Мережа ПК на {0}: {1}', i, "OK" if ok else "—"), "sys"))
        # автопідключення, коли плата з'явилась і доступна
        if run and not need_net and not self.link and self.cmb_via.currentData() == "adb" \
                and (settings.get("lf_autoconnect") or self._flow == "wait_boot"):
            key = ",".join(d.serial or d.path for d in run)
            if key not in self._auto_tried:
                self._auto_tried.add(key)
                self.jobs.run(hostnet.find_board, ok=self._on_found)
        if not run:
            self._auto_tried = {k for k in self._auto_tried if k.startswith("enx")}
        if need_net and self._flow == "wait_boot" and need_net not in self._auto_tried:
            self._auto_tried.add(need_net)
            self.notify.emit(_T("Luckfox прошито"), _T("Плата завантажилась, але в ПК немає мережі для неї — натисніть "
                                                     "«Налаштувати мережу ПК», далі все продовжиться само."), "warn")
        self._flash_devices_changed(flash)

    def _on_found(self, res):
        ip, ports = res
        if ip and not self.link and ports.get("adb"):
            self.ed_host.setText(ip)
            self.connect_board()

    def setup_hostnet(self):
        iface = getattr(self, "_need_net", None)
        if not iface:
            return
        if platform.system() == "Linux" and hostnet.has_nmcli():
            msg = _TF('Створити в NetworkManager профіль «{0}»: адреса {1}/24 лише на USB-мережі плати ({2}), без '
                      'маршруту за замовчуванням — інтернет через Wi-Fi/Ethernet не зміниться. Далі програма '
                      'вмикатиме його сама, коли підключите плату.\n\nВидалити: nmcli connection delete "{0}"',
                      hostnet.NM_PROFILE, L.HOST_IP, iface)
        else:
            msg = _TF('Додати адресу {0}/24 інтерфейсу {1} (потрібен пароль адміністратора, до перепідключення).',
                      L.HOST_IP, iface)
        if QMessageBox.question(self, _T("Мережа ПК"), msg) != QMessageBox.StandardButton.Yes:
            return
        self._auto_tried.add(iface)
        self.jobs.run(hostnet.setup_host_network, iface, ok=self._hostnet_done,
                      fail=lambda e: self._log(e, "err"))

    def _hostnet_done(self, res):
        ok, text = res
        self._log(text or (_T("Мережу ПК налаштовано") if ok else _T("Не вдалося")), "sys" if ok else "err")
        if ok:
            self._auto_tried = {k for k in self._auto_tried if k.startswith("enx")}
        QTimer.singleShot(1500, self.scan_usb)

    # ================================================================ опитування
    def refresh(self):
        if not self.link or self._busy:
            return
        link = self.link

        def work():
            out, _ = link.run(L.PROBE, 30)
            info = L.parse_probe(out)
            if info.get("luckfox_config"):
                d, _ = link.run("luckfox-config show 2>/dev/null", 40)
                info["_pins"] = d
            return info
        self._busy = True
        self.jobs.run(work, ok=self._on_info, fail=self._on_fail)

    def _on_info(self, info):
        self._busy = False
        if self.link is None:
            return
        if not info.get("model") and not info.get("os"):
            self._on_fail(_T("Плата відповіла, але це не схоже на Linux-плату"))
            return
        self.info = info
        self.pins = L.parse_pins(info.get("_pins", "")) if info.get("_pins") else ("", [], {})
        self._set_connected(True)
        self.chip.set(f"{info['board']} · {self.link.label}", "ok")
        self._fill_overview()
        self._fill_setup()
        self._fill_pins()
        self._fill_network()
        self._fill_flash_board()
        if self._flow == "wait_boot":
            self._flow_end()
            self.lbl_stage.setText(_T("Готово ✅ · налаштування…"))
            self._log(_T("Плата завантажилась із нового образу — налаштовую…"), "sys")
            self.tabs.setCurrentIndex(1)
            QTimer.singleShot(300, self.setup_all)

    def _on_fail(self, err):
        self._busy = False
        self._log(err, "err")
        if self.link and not self.info:
            hint = ""
            if isinstance(self.link, AdbLink) and getattr(self, "_need_net", None):
                hint = " " + _T("Спершу налаштуйте мережу ПК (кнопка вище).")
            self.notify.emit(_T("Linux-плата"), _TF('Не вдалося підключитись: {0}', err) + hint, "alert")
            self.link = None
            self._set_connected(False)

    # ---------------------------------------------------------------- виконання дій
    def _do(self, title, fn, then_refresh=True, ok_msg=None):
        """fn(link) у фоні; лог; після — оновити стан."""
        if not self.link:
            return
        link = self.link
        self._log(title + "…", "sys")

        def done(res):
            if isinstance(res, str) and res.strip():
                self._log(res.strip(), "rx")
            self._log(ok_msg or _TF('{0}: готово', title), "ok")
            if then_refresh:
                QTimer.singleShot(300, self.refresh)

        def fail(e):
            self._log(_TF('{0}: {1}', title, e), "err")
            self.notify.emit(title, e[:300], "alert")
        self.jobs.run(fn, link, ok=done, fail=fail)

    def _log(self, text, kind="rx"):
        self.log.log(text, {"sys": "sys", "err": "err", "ok": "ok", "rx": "rx", "warn": "warn"}.get(kind, "rx"))

    # ================================================================ Огляд
    def _build_overview(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        # плату ще не підключено — замість порожньої картки підказка з кнопкою
        self.ov_empty = EmptyState(FIF.LEAF, _T("Плата не підключена"),
                                   _T("Підключіть Luckfox кабелем USB-C — програма знайде її сама, або натисніть "
                                      "«Підключити»."), _T("Підключити"))
        self.ov_empty.action_clicked.connect(self.toggle_connect)
        self.ov_empty.setMinimumHeight(220)
        v.addWidget(self.ov_empty)
        card = Card(_T("Плата"))
        self.card_board = card
        self.lbl_model = QLabel()
        f = self.lbl_model.font()
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.lbl_model.setFont(f)
        card.body.addWidget(self.lbl_model)
        self.grid_info = QGridLayout()
        self.grid_info.setHorizontalSpacing(18)
        self.grid_info.setVerticalSpacing(4)
        card.body.addLayout(self.grid_info)
        v.addWidget(card)
        self.card_problems = Card(_T("Що варто зробити"))
        self.box_problems = QVBoxLayout()
        self.card_problems.body.addLayout(self.box_problems)
        v.addWidget(self.card_problems)
        self.card_quick = Card(_T("Швидкі дії"))
        self.btn_cam = PushButton(FIF.CAMERA, _T("Камера плати в «Камерах»"))
        self.btn_cam.setToolTip(_T("rkipc на платі віддає відео з CSI-камери по RTSP: rtsp://<плата>/live/0"))
        self.btn_cam.clicked.connect(self.open_board_camera)
        self.btn_ssh_open = PushButton(FIF.COMMAND_PROMPT, _T("Відкрити в SSH"))
        self.btn_ssh_open.clicked.connect(self.open_in_ssh)
        self.btn_serial = PushButton(FIF.COMMAND_PROMPT, _T("UART плати в Serial-моніторі"))
        self.btn_serial.setToolTip(_T("Порти /dev/ttyS* плати через SSH (потрібен SSH і python3 на платі)"))
        self.btn_serial.clicked.connect(self.open_board_serial)
        self.btn_reboot = PushButton(FIF.UPDATE, _T("Перезавантажити"))
        self.btn_reboot.clicked.connect(self.reboot)
        self.card_quick.body.addLayout(_row(self.btn_ssh_open, self.btn_serial, self.btn_cam, self.btn_reboot))
        v.addWidget(self.card_quick)
        hint = Card(_T("Як підключити Luckfox"))
        hint.body.addWidget(_note(_T(
            "1. Підключіть плату кабелем USB-C до ПК (на Ultra — з образом у режимі «USB device»).\n"
            "2. Плата з'явиться як USB-мережа (RNDIS) і ADB на 172.32.0.93. Якщо ПК не має адреси в цій мережі, "
            "з'явиться кнопка «Налаштувати мережу ПК».\n"
            "3. Програма підключиться по ADB сама: без драйверів, утиліти adb і пароля.\n"
            "Стандартні дані входу: Buildroot — root / luckfox; Ubuntu — pico / luckfox (адреса 172.32.0.70).\n"
            "Налагоджувальний UART: 115200 8N1 (Pico / Mini — UART2).")))
        v.addWidget(hint)
        v.addStretch(1)
        self._fill_overview()
        return w

    def _fill_overview(self):
        if not hasattr(self, "grid_info"):
            return
        while self.grid_info.count():
            it = self.grid_info.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        while self.box_problems.count():
            it = self.box_problems.takeAt(0)
            if it.layout():
                while it.layout().count():
                    x = it.layout().takeAt(0)
                    if x.widget():
                        x.widget().deleteLater()
            elif it.widget():
                it.widget().deleteLater()
        info = self.info
        self.card_quick.setVisible(bool(info))
        self.card_problems.setVisible(bool(info))
        self.card_board.setVisible(bool(info))
        self.ov_empty.setVisible(not info)
        if not info:
            return
        self.lbl_model.setText(info.get("board", "?"))
        for r, (k, val) in enumerate(L.summary_rows(info)):
            a = set_secondary(CaptionLabel(k))
            b = BodyLabel(val)
            b.setWordWrap(True)
            b.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.grid_info.addWidget(a, r, 0, Qt.AlignmentFlag.AlignTop)
            self.grid_info.addWidget(b, r, 1)
        self.grid_info.setColumnStretch(1, 1)
        probs = L.problems(info)
        if not probs:
            self.box_problems.addWidget(StatusBadge(_T("Усе гаразд"), "ok"), 0, Qt.AlignmentFlag.AlignLeft)
        actions = {"ssh": (_T("Увімкнути SSH"), self.enable_ssh), "time": (_T("Синхронізувати час"), self.sync_time),
                   "telnet": (_T("Вимкнути telnet"), lambda: self.set_telnet(False)),
                   "password": (_T("Змінити пароль"), lambda: self.tabs.setCurrentIndex(1))}
        for level, text, act in probs:
            h = QHBoxLayout()
            h.addWidget(StatusBadge(LEVEL_TEXT[level], LEVEL_KIND[level]), 0, Qt.AlignmentFlag.AlignTop)
            lab = BodyLabel(text)
            lab.setWordWrap(True)
            h.addWidget(lab, 1)
            if act in actions:
                b = PushButton(actions[act][0])
                b.clicked.connect(actions[act][1])
                h.addWidget(b)
            self.box_problems.addLayout(h)
        self.btn_cam.setVisible(bool(info.get("rkipc")))
        ssh_ok = "sshd" in info.get("running", [])
        self.btn_ssh_open.setEnabled(ssh_ok)
        self.btn_serial.setEnabled(ssh_ok)
        tip = "" if ssh_ok else _T("Спершу увімкніть SSH на вкладці «Перше налаштування»")
        self.btn_ssh_open.setToolTip(tip)

    # ================================================================ Перше налаштування
    def _build_setup(self):
        w = QWidget()
        self.box_setup = w
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)

        c = Card(_T("Усе рекомендоване одним кліком"),
                 _T("Час із ПК і часовий пояс → SSH (з виправленням образу, якщо треба) → ваш SSH-ключ → "
                    "вимкнути telnet → профіль у розділі SSH. Пароль змінюється окремо нижче."))
        self.btn_all = PrimaryPushButton(FIF.SETTING, _T("Налаштувати плату"))
        self.btn_all.clicked.connect(self.setup_all)
        c.body.addLayout(_row(self.btn_all))
        v.addWidget(c)

        c = Card(_T("Час"), _T("У Luckfox немає батарейки годинника: після кожного ввімкнення — 1970 рік, "
                              "а без інтернету NTP не допоможе. Програма ставить час із ПК."))
        self.lbl_time = QLabel()
        self.chk_tz = CheckBox(_TF('Часовий пояс як на ПК ({0})', L.host_posix_tz()))
        self.chk_tz.setChecked(True)
        self.chk_autotime = CheckBox(_T("Ставити час щоразу при підключенні"))
        self.chk_autotime.setChecked(bool(settings.get("lf_autotime")))
        self.chk_autotime.toggled.connect(lambda v: settings.put(lf_autotime=v))
        b = PushButton(FIF.DATE_TIME, _T("Синхронізувати з ПК"))
        b.clicked.connect(self.sync_time)
        c.body.addLayout(_row(self.lbl_time, b))
        c.body.addLayout(_row(self.chk_tz, self.chk_autotime))
        v.addWidget(c)

        c = Card("SSH")
        self.lbl_ssh = QLabel()
        self.lbl_ssh.setWordWrap(True)
        c.body.addWidget(self.lbl_ssh)
        self.btn_ssh = PushButton(FIF.VPN, _T("Увімкнути SSH"))
        self.btn_ssh.clicked.connect(self.enable_ssh)
        self.cmb_key = QComboBox()
        self.cmb_key.setMinimumWidth(260)
        self.btn_key = PushButton(FIF.VPN, _T("Додати ключ на плату"))
        self.btn_key.clicked.connect(self.install_key)
        self.btn_profile = PushButton(FIF.ADD, _T("Профіль у розділі SSH"))
        self.btn_profile.clicked.connect(self.create_profile)
        c.body.addLayout(_row(self.btn_ssh, self.cmb_key, self.btn_key))
        c.body.addLayout(_row(self.btn_profile))
        v.addWidget(c)

        c = Card(_T("Пароль root"), _T("Стандартний пароль luckfox однаковий на всіх платах — змініть, якщо плата "
                                      "буде в мережі. ADB по USB пароля не потребує."))
        self.ed_pw1 = PasswordLineEdit()
        self.ed_pw1.setPlaceholderText(_T("Новий пароль"))
        self.ed_pw2 = PasswordLineEdit()
        self.ed_pw2.setPlaceholderText(_T("Ще раз"))
        for e in (self.ed_pw1, self.ed_pw2):
            e.setFixedWidth(200)
        b = PushButton(_T("Змінити пароль"))
        b.clicked.connect(self.change_password)
        self.lbl_pw = QLabel()
        c.body.addLayout(_row(self.ed_pw1, self.ed_pw2, b, self.lbl_pw))
        v.addWidget(c)

        c = Card(_T("Ім'я й доступ"))
        self.ed_hostname = LineEdit()
        self.ed_hostname.setFixedWidth(200)
        b = PushButton(_T("Змінити ім'я"))
        b.clicked.connect(self.set_hostname)
        c.body.addLayout(_row(QLabel(_T("Ім'я хоста:")), self.ed_hostname, b))
        self.lbl_telnet = QLabel()
        self.btn_telnet = PushButton()
        self.btn_telnet.clicked.connect(lambda: self.set_telnet("telnetd" not in self.info.get("running", [])))
        c.body.addLayout(_row(self.lbl_telnet, self.btn_telnet))
        v.addWidget(c)
        v.addStretch(1)
        return w

    def _fill_setup(self):
        info = self.info
        skew = info.get("clock_skew", 0)
        when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + skew))
        self.lbl_time.setText(_TF('На платі (UTC): {0}', when) +
                              ("  ✅" if abs(skew) < 120 else _TF('  ⚠️ різниця {0}', L.human_delta(skew))))
        sshd = info.get("sshd", "")
        running = "sshd" in info.get("running", [])
        if running:
            txt = _TF('✅ SSH працює: ssh root@{0}', self._board_ip())
        elif sshd.startswith("broken"):
            txt = _TF('⛔ sshd не запускається: в образі бракує {0}. «Увімкнути SSH» додасть порожню бібліотеку-'
                      'заглушку (програмі з неї нічого не потрібно), згенерує ключі хоста й запустить сервер.',
                      sshd.split(':', 1)[1].strip())
        elif sshd == "missing":
            txt = _T("В образі немає OpenSSH. Працюйте через ADB або прошийте новіший образ.")
        else:
            txt = _T("SSH-сервер не запущений.")
        if info.get("authkeys"):
            txt += _TF('  · ключів на платі: {0}', info['authkeys'])
        self.lbl_ssh.setText(txt)
        self.btn_ssh.setEnabled(not running and sshd != "missing")
        self.cmb_key.clear()
        for path, key in L.local_public_keys():
            self.cmb_key.addItem(f"{os.path.basename(path)} · {key.split()[-1] if len(key.split()) > 2 else ''}", path)
        if not self.cmb_key.count():
            self.cmb_key.addItem(_T("(у ~/.ssh немає ключів — буде створено ed25519)"), "")
        self.ed_hostname.setText(info.get("hostname", ""))
        tel = "telnetd" in info.get("running", [])
        self.lbl_telnet.setText(_T("⚠️ Telnet увімкнено (порт 23, root без пароля)") if tel else _T("Telnet вимкнено ✅"))
        self.btn_telnet.setText(_T("Вимкнути telnet") if tel else _T("Увімкнути telnet"))
        self.lbl_pw.setText(_T("стандартний (luckfox)") if L.is_default_password(info) else _T("змінено ✅"))
        if settings.get("lf_autotime") and abs(skew) > 120 and not getattr(self, "_time_set_once", False):
            self._time_set_once = True
            self.sync_time()

    def _board_ip(self):
        if isinstance(self.link, AdbLink):
            return self.link.host
        if isinstance(self.link, SshLink):
            return self.link.host or "?"
        return L.USB_IP

    def sync_time(self):
        tz = L.host_posix_tz() if self.chk_tz.isChecked() else None
        self._do(_T("Час із ПК"), lambda link: check(link, L.time_command(None, tz)))

    def enable_ssh(self):
        def work(link):
            out = []
            if self.info.get("sshd", "").startswith("broken"):
                for path, (data, mode) in L.ssh_fix_files().items():
                    o, code = link.run(f"[ -e {path} ] && echo exists")
                    if "exists" not in o:
                        link.push(data, path, mode)
                        out.append(_TF('записано {0} ({1} байт)', path, len(data)))
            o, code = link.run(L.SSH_START, 90)
            if code:
                raise LinkError(o.strip() or _T("sshd не запустився"))
            out.append(o.strip())
            return "\n".join(x for x in out if x)
        self._do(_T("Увімкнення SSH"), work, ok_msg=_TF('SSH працює: ssh root@{0}', self._board_ip()))

    def _pubkey(self):
        path = self.cmb_key.currentData()
        if path:
            with open(path, encoding="utf-8") as f:
                return path, f.read().strip()
        # ключа немає — створюємо ed25519 (paramiko не вміє, тож через ssh-keygen ПК)
        import shutil
        import subprocess
        if not shutil.which("ssh-keygen"):
            raise LinkError(_T("На ПК немає ssh-keygen, а в ~/.ssh немає ключа"))
        priv = os.path.expanduser("~/.ssh/id_ed25519")
        if not os.path.exists(priv):
            os.makedirs(os.path.dirname(priv), mode=0o700, exist_ok=True)
            subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", priv, "-C", "dev-toolkit"],
                           check=True, capture_output=True, timeout=30)
        with open(priv + ".pub", encoding="utf-8") as f:
            return priv + ".pub", f.read().strip()

    def install_key(self):
        try:
            path, key = self._pubkey()
        except Exception as e:
            self._log(str(e), "err")
            return
        self._key_path = path[:-4]
        self._do(_TF('Ключ {0} на плату', os.path.basename(path)), lambda link: check(link, L.authorized_key_command(key)))

    def _profile_name(self):
        return f"{self.info.get('board', 'Luckfox')} ({self._board_ip()})"

    def create_profile(self, quiet=False):
        from ssh import profiles_io
        name = self._profile_name()
        key = getattr(self, "_key_path", "") or ""
        if not key and self.cmb_key.currentData():
            key = self.cmb_key.currentData()[:-4]
        prof = dict(profiles_io.DEFAULT_PROFILE, host=self._board_ip(), port=22, username="root", group="Luckfox",
                    notes=_T("Створено розділом «Linux-плати»"), tags=["luckfox"])
        if key and os.path.exists(key) and int(self.info.get("authkeys") or 0) > 0:
            prof.update(auth_type="key", key_path=key)
        else:
            pw = getattr(self, "_new_password", None) or (L.DEFAULT_LOGIN["buildroot"][1]
                                                          if L.is_default_password(self.info) else "")
            if not pw:
                pw, ok = QInputDialog.getText(self, _T("Пароль root"), _T("Пароль root для профілю SSH:"),
                                              QLineEdit.EchoMode.Password)
                if not ok:
                    return
            prof.update(auth_type="password", password=pw)
        profiles_io.upsert(name, prof)
        self.reload_profiles()
        self._log(_TF('Профіль SSH «{0}» збережено', name), "ok")
        if not quiet:
            self.notify.emit(_T("Профіль SSH"), _TF('«{0}» — у розділі SSH', name), "success")
        return name

    def change_password(self):
        a, b = self.ed_pw1.text(), self.ed_pw2.text()
        if not a or a != b:
            self.lbl_pw.setText(_T("паролі не збігаються") if a else _T("введіть пароль"))
            return
        if len(a) < 6:
            self.lbl_pw.setText(_T("щонайменше 6 символів"))
            return
        self._new_password = a
        self.ed_pw1.clear()
        self.ed_pw2.clear()
        self._do(_T("Зміна пароля root"), lambda link: check(link, L.password_command("root", a)),
                 ok_msg=_T("Пароль root змінено (стара копія: /etc/shadow.edt-bak)"))

    def set_hostname(self):
        try:
            cmd = L.hostname_command(self.ed_hostname.text().strip())
        except ValueError as e:
            self._log(str(e), "err")
            return
        self._do(_T("Ім'я хоста"), lambda link: check(link, cmd))

    def set_telnet(self, enable):
        self._do(_T("Telnet увімкнено") if enable else _T("Вимкнення telnet"),
                 lambda link: check(link, L.telnet_command(enable)))

    def setup_all(self):
        info = dict(self.info)
        tz = L.host_posix_tz() if self.chk_tz.isChecked() else None
        try:
            keypath, key = self._pubkey()
        except Exception as e:
            keypath, key = "", ""
            self._log(_TF('Ключ SSH пропущено: {0}', e), "warn")

        def work(link):
            steps = []
            check(link, L.time_command(None, tz))
            steps.append(_T("✓ час і часовий пояс"))
            if "sshd" not in info.get("running", []) and info.get("sshd") != "missing":
                if info.get("sshd", "").startswith("broken"):
                    for path, (data, mode) in L.ssh_fix_files().items():
                        o, _ = link.run(f"[ -e {path} ] && echo exists")
                        if "exists" not in o:
                            link.push(data, path, mode)
                    steps.append(_T("✓ виправлено образ (libmd.so.0)"))
                o, code = link.run(L.SSH_START, 90)
                if code:
                    raise LinkError(_TF('SSH: {0}', o.strip()))
                steps.append(_T("✓ SSH запущено"))
            if key:
                check(link, L.authorized_key_command(key))
                steps.append(_TF('✓ ключ {0}', os.path.basename(keypath)))
            if "telnetd" in info.get("running", []):
                check(link, L.telnet_command(False))
                steps.append(_T("✓ telnet вимкнено"))
            return "\n".join(steps)

        def done(res):
            self._log(res, "ok")
            if keypath:
                self._key_path = keypath[:-4]
            self.info["authkeys"] = "1" if key else self.info.get("authkeys")
            name = self.create_profile(quiet=True)
            self.notify.emit(_T("Плату налаштовано"), _TF('Профіль SSH: {0}', name or "—"), "success")
            QTimer.singleShot(400, self.refresh)
        self._log(_T("Налаштування плати…"), "sys")
        self.jobs.run(work, self.link, ok=done, fail=lambda e: self._log(e, "err"))

    # ================================================================ Піни
    def _build_pins(self):
        w = QWidget()
        self.box_pins = w
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        split = QSplitter(Qt.Orientation.Horizontal)
        c = Card(_T("Розпіновка"), _T("З luckfox-config плати; * — увімкнена функція"))
        self.lbl_pins_title = QLabel()
        c.body.addWidget(self.lbl_pins_title)
        self.tbl_pins = QTableWidget(0, 4)
        self.tbl_pins.setHorizontalHeaderLabels([_T("Функції"), _T("Пін"), _T("Пін"), _T("Функції")])
        self.tbl_pins.verticalHeader().setVisible(False)
        self.tbl_pins.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_pins.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        hh = self.tbl_pins.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for i in (1, 2):
            hh.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_pins.setFont(mono_font())
        self.tbl_pins.setMinimumHeight(360)
        c.body.addWidget(self.tbl_pins, 1)
        split.addWidget(c)
        c = Card(_T("Інтерфейси"), _T("Увімкнення тим самим кодом, що й меню luckfox-config; діє одразу й після "
                                     "перезавантаження"))
        self.tbl_funcs = QTableWidget(0, 4)
        self.tbl_funcs.setHorizontalHeaderLabels([_T("Інтерфейс"), _T("Піни"), _T("Пристрій"), _T("Стан")])
        self.tbl_funcs.verticalHeader().setVisible(False)
        self.tbl_funcs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_funcs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_funcs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        fh = self.tbl_funcs.horizontalHeader()
        fh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_funcs.itemSelectionChanged.connect(self._func_selected)
        c.body.addWidget(self.tbl_funcs, 1)
        self.ed_speed = LineEdit()
        self.ed_speed.setPlaceholderText(_T("швидкість, Гц"))
        self.ed_speed.setFixedWidth(130)
        self.btn_func_on = PrimaryPushButton(_T("Увімкнути"))
        self.btn_func_on.clicked.connect(lambda: self.set_func(True))
        self.btn_func_off = PushButton(_T("Вимкнути"))
        self.btn_func_off.clicked.connect(lambda: self.set_func(False))
        c.body.addLayout(_row(self.ed_speed, self.btn_func_on, self.btn_func_off))
        self.lbl_func = _note("")
        c.body.addWidget(self.lbl_func)
        split.addWidget(c)
        split.setSizes([520, 520])
        v.addWidget(split, 1)
        c = Card(_T("Камера й USB"), _T("Записуються в дерево пристроїв на флеші — діють після перезавантаження"))
        self.lbl_csi = QLabel()
        self.btn_csi = PushButton()
        self.btn_csi.clicked.connect(self.toggle_csi)
        c.body.addLayout(_row(self.lbl_csi, self.btn_csi))
        self.lbl_usbmode = QLabel()
        self.btn_usbmode = PushButton()
        self.btn_usbmode.clicked.connect(self.toggle_usb_mode)
        c.body.addLayout(_row(self.lbl_usbmode, self.btn_usbmode))
        v.addWidget(c)
        return w

    def _fill_pins(self):
        title, rows, funcs = self.pins
        self.lbl_pins_title.setText(title or (_T("luckfox-config на платі не знайдено") if self.info else ""))
        self.tbl_pins.setRowCount(len(rows))
        on_color = QColor(kind_color("ok"))
        for r, (lf, lp, rp, rf) in enumerate(rows):
            for c, val in enumerate((" · ".join(x.lstrip("*") for x in lf), lp, rp,
                                     " · ".join(x.lstrip("*") for x in rf))):
                it = QTableWidgetItem(val)
                if c in (1, 2):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if val in ("GND",):
                        it.setForeground(QColor(kind_color("dim")))
                    elif val in ("VBUS", "3V3", "1V8", "VSYS", "5V"):
                        it.setForeground(QColor(kind_color("err")))
                marked = [x for x in (lf if c == 0 else rf if c == 3 else []) if x.startswith("*")]
                if marked:
                    it.setForeground(on_color)
                    it.setToolTip(_TF('Увімкнено: {0}', ', '.join(x.lstrip('*') for x in marked)))
                self.tbl_pins.setItem(r, c, it)
        keys = sorted(funcs, key=lambda k: ({"UART": 0, "I2C": 1, "SPI": 2, "PWM": 3}[funcs[k]["kind"]],
                                            funcs[k]["bus"], funcs[k]["mux"]))
        self.tbl_funcs.setRowCount(len(keys))
        for r, k in enumerate(keys):
            d = funcs[k]
            on = L.func_enabled(k, self.info)
            sig = ", ".join(f"{s.split('_')[-1]}={p}" for s, p in zip(d["signals"], d["pins"]))
            for c, val in enumerate((k, sig, L.func_device(k), _T("увімкнено") if on else "—")):
                it = QTableWidgetItem(val)
                it.setData(Qt.ItemDataRole.UserRole, k)
                if on:
                    it.setForeground(on_color)
                self.tbl_funcs.setItem(r, c, it)
        self.tbl_funcs.resizeColumnToContents(0)
        self.tbl_funcs.resizeColumnToContents(2)
        cfg = self.info.get("cfg") or {}
        csi = cfg.get("CSI_ENABLE", "1") != "0"
        self.lbl_csi.setText(_T("CSI-камера: увімкнена (I2C4 зайнято сенсором)") if csi else _T("CSI-камера: вимкнена"))
        self.btn_csi.setText(_T("Вимкнути CSI") if csi else _T("Увімкнути CSI"))
        mode = self.info.get("usb_mode", "")
        self.lbl_usbmode.setText(_TF('USB-порт: {0}', mode or "?"))
        self.btn_usbmode.setText(_T("Перемкнути в host (флешки, камери до плати)") if mode == "peripheral"
                                 else _T("Перемкнути в device (USB-мережа до ПК)"))
        self._func_selected()

    def _sel_func(self):
        items = self.tbl_funcs.selectedItems()
        return items[0].data(Qt.ItemDataRole.UserRole) if items else None

    def _func_selected(self):
        k = self._sel_func()
        on = bool(k and L.func_enabled(k, self.info))
        self.btn_func_on.setEnabled(bool(k) and not on)
        self.btn_func_off.setEnabled(bool(k) and on)
        kind = (self.pins[2].get(k) or {}).get("kind") if k else ""
        self.ed_speed.setVisible(kind in ("I2C", "SPI"))
        self.ed_speed.setPlaceholderText("100000" if kind == "I2C" else "10000000")
        hints = {"UART": _T("Після ввімкнення: /dev/ttyS<N>. Відкрити можна в Serial-моніторі по SSH."),
                 "I2C": _T("Перевірка: i2cdetect -y <N> у консолі."),
                 "SPI": _T("CS0 і MISO вмикаються разом з шиною; пристрій /dev/spidev<N>.0."),
                 "PWM": _T("Керування: /sys/class/pwm/pwmchip<N> (export, period, duty_cycle, enable).")}
        self.lbl_func.setText(hints.get(kind, _T("Виберіть інтерфейс у таблиці")))

    def set_func(self, enable):
        k = self._sel_func()
        if not k:
            return
        speed = self.ed_speed.text().strip() or None
        try:
            cmd = L.func_command(k, enable, int(speed) if speed else None)
        except ValueError:
            self._log(_T("Швидкість — ціле число в Гц"), "err")
            return

        def work(link):
            out, _ = link.run(cmd, 90)
            ok, text = L.lfc_ok(out)
            if not ok:
                raise LinkError(text or _T("luckfox-config не виконався"))
            return text
        self._do(_TF('{0} {1}', k, _T("увімкнення") if enable else _T("вимкнення")), work)

    def toggle_csi(self):
        csi = (self.info.get("cfg") or {}).get("CSI_ENABLE", "1") != "0"
        self._flash_dt(_T("CSI-камера"), L.csi_command(not csi))

    def toggle_usb_mode(self):
        mode = self.info.get("usb_mode", "")
        new = "host" if mode == "peripheral" else "peripheral"
        if new == "host" and QMessageBox.warning(
                self, _T("USB у режимі host"),
                _T("Після перезавантаження плата більше не буде видна ПК по USB (ні мережі, ні ADB). Повернути можна "
                   "по SSH через Ethernet/Wi-Fi, через UART-консоль (luckfox-config) або перепрошивкою. Продовжити?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._flash_dt(_TF('USB → {0}', new), L.usb_mode_command(new))

    def _flash_dt(self, title, cmd):
        def work(link):
            out, _ = link.run(cmd, 120)
            ok, text = L.lfc_ok(out)
            if not ok:
                raise LinkError(text or _T("luckfox-config не виконався"))
            return text

        def done(_):
            if QMessageBox.question(self, title, _T("Зміни діють після перезавантаження. Перезавантажити плату зараз?")) \
                    == QMessageBox.StandardButton.Yes:
                self.reboot(ask=False)
        if not self.link:
            return
        self._log(title + "…", "sys")
        self.jobs.run(work, self.link, ok=done, fail=lambda e: self._log(e, "err"))

    # ================================================================ Мережа
    def _build_network(self):
        w = QWidget()
        self.box_net = w
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        c = Card(_T("Адреси плати"))
        self.lbl_addrs = QLabel()
        self.lbl_addrs.setWordWrap(True)
        self.lbl_addrs.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_addrs.setFont(mono_font())
        c.body.addWidget(self.lbl_addrs)
        v.addWidget(c)
        c = Card(_T("USB-мережа"), _T("Адреса плати на USB-кабелі (S90usb0config). Змінюйте, лише якщо підмережа "
                                     "172.32.x.x конфліктує з вашою; після зміни налаштуйте адресу ПК."))
        self.ed_usbip = LineEdit()
        self.ed_usbip.setFixedWidth(160)
        b = PushButton(_T("Застосувати після перезавантаження"))
        b.clicked.connect(self.set_usb_ip)
        c.body.addLayout(_row(QLabel(_T("Адреса usb0:")), self.ed_usbip, b))
        v.addWidget(c)
        self.card_eth = Card("Ethernet (eth0)", _T("Pico Plus / Pro / Max / Ultra. Скрипт /etc/init.d/S99edt_eth0 "
                                                   "зберігає налаштування після перезавантаження."))
        self.cmb_eth = QComboBox()
        self.cmb_eth.addItem("DHCP", "dhcp")
        self.cmb_eth.addItem(_T("Статична"), "static")
        self.ed_eth_ip = LineEdit()
        self.ed_eth_ip.setPlaceholderText("192.168.1.50")
        self.ed_eth_prefix = LineEdit()
        self.ed_eth_prefix.setText("24")
        self.ed_eth_prefix.setFixedWidth(50)
        self.ed_eth_gw = LineEdit()
        self.ed_eth_gw.setPlaceholderText(_T("шлюз"))
        self.ed_eth_dns = LineEdit()
        self.ed_eth_dns.setPlaceholderText("DNS")
        b = PushButton(_T("Застосувати"))
        b.clicked.connect(self.set_eth)
        self.card_eth.body.addLayout(_row(self.cmb_eth, self.ed_eth_ip, QLabel("/"), self.ed_eth_prefix,
                                          self.ed_eth_gw, self.ed_eth_dns, b))
        v.addWidget(self.card_eth)
        self.card_wifi = Card("Wi-Fi (wlan0)", _T("Ultra W / Zero: wpa_supplicant + DHCP. Перевірено не на всіх "
                                                  "образах — подивіться лог нижче."))
        self.ed_ssid = LineEdit()
        self.ed_ssid.setPlaceholderText("SSID")
        self.ed_psk = PasswordLineEdit()
        self.ed_psk.setPlaceholderText(_T("пароль"))
        b = PushButton(_T("Підключити"))
        b.clicked.connect(self.set_wifi)
        self.card_wifi.body.addLayout(_row(self.ed_ssid, self.ed_psk, b))
        v.addWidget(self.card_wifi)
        v.addStretch(1)
        return w

    def _fill_network(self):
        info = self.info
        lines = []
        for x in info.get("iface", []):
            parts = x.split()
            name = parts[0]
            ips = [i.split()[1] for i in info.get("ip", []) if i.split()[0] == name]
            lines.append(f"{name:<7} {parts[1] if len(parts) > 1 else '':<8} {', '.join(ips) or '—':<22} "
                         f"{parts[2] if len(parts) > 2 else ''}")
        if info.get("gw"):
            lines.append(_TF('шлюз: {0}', info['gw']))
        if info.get("dns"):
            lines.append(f"DNS: {info['dns']}")
        self.lbl_addrs.setText("\n".join(lines) or "—")
        self.ed_usbip.setText(info.get("usb_ip", L.USB_IP))
        ifaces = [x.split()[0] for x in info.get("iface", [])]
        self.card_eth.setVisible("eth0" in ifaces or bool((info.get("spec") or {}).get("eth")))
        self.card_wifi.setVisible("wlan0" in ifaces or bool((info.get("spec") or {}).get("wifi")))

    def set_usb_ip(self):
        try:
            cmd = L.usb_ip_command(self.ed_usbip.text().strip())
        except ValueError as e:
            self._log(str(e), "err")
            return
        self._do(_T("Адреса USB-мережі"), lambda link: check(link, cmd),
                 ok_msg=_T("Збережено. Нова адреса — після перезавантаження плати; змініть і адресу ПК."))

    def set_eth(self):
        try:
            cmd = L.eth_command(self.cmb_eth.currentData(), self.ed_eth_ip.text().strip(),
                                int(self.ed_eth_prefix.text() or 24), self.ed_eth_gw.text().strip(),
                                self.ed_eth_dns.text().strip())
        except ValueError as e:
            self._log(str(e), "err")
            return
        self._do("Ethernet", lambda link: check(link, cmd, 60))

    def set_wifi(self):
        try:
            cmd = L.wifi_command(self.ed_ssid.text().strip(), self.ed_psk.text())
        except ValueError as e:
            self._log(str(e), "err")
            return
        self._do("Wi-Fi", lambda link: check(link, cmd, 90))

    # ================================================================ Прошивка
    def _build_flash(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        c = Card(_T("1. Образ"), _T("Офіційні образи Buildroot — архіви «Luckfox_Pico_<модель>_Flash_<дата>.zip» "
                                    "(SPI NAND) або «…_eMMC_…» (Ultra/Zero/Pi). Архів розпаковується автоматично."))
        self.ed_image = LineEdit()
        self.ed_image.setPlaceholderText(_T("архів .zip, папка або update.img"))
        self.ed_image.setText(settings.get("lf_image") or "")
        self.ed_image.editingFinished.connect(self.check_image)
        b1 = PushButton(_T("Файл…"))
        b1.clicked.connect(self.pick_image)
        b2 = PushButton(_T("Папка…"))
        b2.clicked.connect(self.pick_image_dir)
        b3 = PushButton(FIF.DOWNLOAD, _T("Образи Luckfox"))
        b3.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(L.IMAGES_URL)))
        h = QHBoxLayout()
        h.addWidget(self.ed_image, 1)
        for b in (b1, b2, b3):
            h.addWidget(b)
        c.body.addLayout(h)
        self.lbl_image = QLabel()
        self.lbl_image.setWordWrap(True)
        c.body.addWidget(self.lbl_image)
        v.addWidget(c)

        c = Card(_T("2. Утиліта прошивки"))
        self.lbl_tool = QLabel()
        self.lbl_tool.setWordWrap(True)
        self.btn_tool = PushButton(FIF.DOWNLOAD, _T("Завантажити upgrade_tool з wiki Luckfox"))
        self.btn_tool.clicked.connect(self.download_tool)
        self.btn_tool_pick = PushButton(_T("Вказати файл…"))
        self.btn_tool_pick.clicked.connect(self.pick_tool)
        self.btn_udev = PushButton(FIF.VPN, _T("Доступ до USB без sudo (udev)"))
        self.btn_udev.clicked.connect(self.install_udev)
        c.body.addWidget(self.lbl_tool)
        c.body.addLayout(_row(self.btn_tool, self.btn_tool_pick, self.btn_udev))
        v.addWidget(c)

        c = Card(_T("3. Режим прошивки"), _T("Затисніть кнопку BOOT і підключіть USB (Maskrom) — або, якщо плата "
                                             "працює, перезавантажте її в Loader кнопкою нижче."))
        self.lbl_flashdev = QLabel()
        self.lbl_flashdev.setWordWrap(True)
        self.btn_loader = PushButton(FIF.DOWNLOAD, _T("Перевести підключену плату в режим прошивки"))
        self.btn_loader.clicked.connect(self.reboot_loader)
        c.body.addWidget(self.lbl_flashdev)
        c.body.addLayout(_row(self.btn_loader))
        v.addWidget(c)

        c = Card(_T("4. Прошивка"), _T("Записує весь образ: усі дані й налаштування на платі буде стерто. "
                                       "Якщо плата зараз підключена й працює, програма сама переведе її в режим "
                                       "прошивки."))
        self.btn_flash = PrimaryPushButton(FIF.SEND, "")
        self.btn_flash.clicked.connect(self.start_flash)
        self.chk_flash_setup = CheckBox(_T("Після прошивки одразу налаштувати: час, SSH, ваш ключ, без telnet, "
                                           "профіль SSH"))
        self.chk_flash_setup.setChecked(bool(settings.get("lf_setup_after_flash")))
        self.chk_flash_setup.toggled.connect(lambda v: (settings.put(lf_setup_after_flash=v), self._flash_btn_text()))
        self._flash_btn_text()
        self.btn_flash_stop = PushButton(FIF.CLOSE, _T("Зупинити"))
        self.btn_flash_stop.clicked.connect(self.stop_flash)
        self.btn_flash_stop.setEnabled(False)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.lbl_stage = QLabel()
        c.body.addLayout(_row(self.btn_flash, self.btn_flash_stop, self.lbl_stage))
        c.body.addWidget(self.chk_flash_setup)
        c.body.addWidget(self.bar)
        v.addWidget(c)
        if platform.system() == "Windows":
            c = Card("Windows", _T("upgrade_tool є лише для Linux. На Windows: RK Driver Assistant + SocToolKit "
                                   "(RV1106 → Firmware → Upgrade)."))
            b = PushButton("SocToolKit")
            b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(fl.SOCTOOLKIT_URL)))
            b2 = PushButton(_T("Драйвер RK"))
            b2.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(fl.DRIVER_URL)))
            c.body.addLayout(_row(b, b2))
            v.addWidget(c)
        v.addStretch(1)
        self._update_tool()
        QTimer.singleShot(0, self.check_image)
        return w

    def pick_image(self):
        p, _ = QFileDialog.getOpenFileName(self, _T("Образ Luckfox"), os.path.dirname(self.ed_image.text()),
                                           _T("Образи (*.zip *.img);;Усі файли (*)"))
        if p:
            self.ed_image.setText(p)
            self.check_image()

    def pick_image_dir(self):
        p = QFileDialog.getExistingDirectory(self, _T("Папка з образом"), os.path.dirname(self.ed_image.text()))
        if p:
            self.ed_image.setText(p)
            self.check_image()

    def check_image(self):
        p = self.ed_image.text().strip()
        settings.put(lf_image=p)
        self._image = None
        if not p:
            self.lbl_image.setText(_T("Виберіть образ"))
            return
        if not os.path.exists(p):
            self.lbl_image.setText(_T("⛔ Файл не знайдено"))
            return
        img, notes = fl.check_image(p, self.info.get("board", ""))
        self._image_errors = [t for lvl, t in notes if lvl == "err"]
        self._image = img or (p if p.lower().endswith(".zip") else None)
        self.lbl_image.setText("\n".join(f"{LEVEL_ICON[l]} {t}" for l, t in notes) or "")

    def _fill_flash_board(self):
        self.check_image()

    def _update_tool(self):
        if not fl.supported():
            self.lbl_tool.setText(_T("upgrade_tool працює лише на Linux x86_64."))
            for b in (self.btn_tool, self.btn_tool_pick, self.btn_udev):
                b.setEnabled(False)
            return
        p = fl.find_upgrade_tool(settings.get("lf_upgrade_tool") or "")
        self._tool = p
        self.lbl_tool.setText(_TF('✅ {0}', p) if p else
                              _T("upgrade_tool (Rockchip, закрита утиліта) не знайдено. Програма може завантажити "
                                 "офіційний архів v2.17 з wiki.luckfox.com."))

    def download_tool(self):
        if QMessageBox.question(self, "upgrade_tool",
                                _TF('Завантажити {0} і розпакувати в папку програми?', fl.UPGRADE_TOOL_URL)) \
                != QMessageBox.StandardButton.Yes:
            return
        self._log(_T("Завантаження upgrade_tool…"), "sys")
        self.jobs.run(fl.download_upgrade_tool, ok=lambda p: (self._log(_TF('upgrade_tool: {0}', p), "ok"),
                                                              self._update_tool()),
                      fail=lambda e: self._log(e, "err"))

    def pick_tool(self):
        p, _ = QFileDialog.getOpenFileName(self, "upgrade_tool")
        if p:
            settings.put(lf_upgrade_tool=p)
            self._update_tool()

    def install_udev(self):
        from devices.usb_scan import install_command, udev_file
        text = udev_file([(0x2207, None, "Rockchip (Luckfox: Maskrom / Loader / ADB)", "")], mode="uaccess")
        fd, path = tempfile.mkstemp(suffix=".rules", prefix="edt-rockchip-")
        with os.fdopen(fd, "w") as f:
            f.write(text)
        cmd = install_command(path, "70-edt-rockchip.rules")
        if QMessageBox.question(self, "udev", _TF('Встановити правило (пароль адміністратора):\n\n{0}', text)) \
                != QMessageBox.StandardButton.Yes:
            return
        p = QProcess(self)
        p.finished.connect(lambda code, _s: self._log(_T("Правило udev встановлено — перепідключіть плату") if code == 0
                                                       else _T("Правило не встановлено"), "ok" if code == 0 else "err"))
        p.start("pkexec", ["sh", "-c", cmd])
        self._udev_proc = p

    def _flash_devices_changed(self, flash):
        if not hasattr(self, "lbl_flashdev"):
            return
        if flash:
            d = flash[0]
            acc = os.access(d.devnode, os.W_OK) if d.devnode else True
            self.lbl_flashdev.setText(f"🟠 {d.title}" + ("" if acc else "\n" + _T("⚠️ Немає доступу до USB-пристрою: "
                                                                                    "натисніть «Доступ до USB без sudo» "
                                                                                    "або прошивка піде через pkexec.")))
            self._flash_acc = acc
            if self._flow == "wait_loader" and not self.proc:
                self._flow = "flashing"
                self._log(_TF("Плата в режимі прошивки: {0}", d.title), "ok")
                QTimer.singleShot(1500, lambda: self._flash_go(self._flow_src))   # Loader потребує мить на старт
                self._flash_dev_seen = True
                return
            if not self._flash_dev_seen and self.tabs.currentIndex() != 4 and not self.proc:
                self.notify.emit(_T("Rockchip у режимі прошивки"), _T("Відкрийте вкладку «Прошивка»"), "info")
            self._flash_dev_seen = True
        else:
            self._flash_dev_seen = False
            self.lbl_flashdev.setText(_T("Плати в режимі прошивки не видно."))

    def reboot_loader(self):
        if QMessageBox.question(self, _T("Режим прошивки"),
                                _T("Перезавантажити плату в Loader? Вона зникне з мережі до прошивки або "
                                   "перепідключення живлення.")) != QMessageBox.StandardButton.Yes:
            return
        link = self.link
        self.disconnect_board()
        self._log(_T("Перезавантаження в режим прошивки…"), "sys")
        self.jobs.run(lambda: link.run(L.REBOOT_LOADER, 10) if link else None,
                      ok=lambda _: self._log(_T("Чекаємо на плату в режимі прошивки…"), "sys"),
                      fail=lambda e: self._log(e, "warn"))

    def start_flash(self):
        if self.proc:
            return
        self.check_image()
        src = self._image
        if not src:
            self._log(_T("Виберіть правильний образ"), "err")
            self.tabs.setCurrentIndex(4)
            return
        if getattr(self, "_image_errors", None) and QMessageBox.warning(
                self, _T("Образ"), "\n".join(self._image_errors) + "\n\n" + _T("Усе одно прошити?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not getattr(self, "_tool", ""):
            self._log(_T("Немає upgrade_tool"), "err")
            return
        if not any(d.mode == "flash" for d in self.devices):
            if self.link and self.info:
                if QMessageBox.warning(
                        self, _T("Прошивка"),
                        _TF("Плата зараз працює. Перевести її в режим прошивки й записати {0}?\n\nУсе на платі буде "
                            "стерто.", os.path.basename(src)),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return
                self._flow_begin("wait_loader", src)
                link = self.link
                self.disconnect_board()
                self.cmb_via.setCurrentIndex(max(0, self.cmb_via.findData("adb")))
                self._log(_T("Перезавантаження в режим прошивки…"), "sys")
                self.lbl_stage.setText(_T("Чекаю на режим прошивки…"))
                self.jobs.run(lambda: link.run(L.REBOOT_LOADER, 10), fail=lambda e: None)
                self._flow_timeout(60, _T("Плата не з'явилась у режимі прошивки. Затисніть BOOT, перепідключіть USB "
                                          "і натисніть «Прошити» ще раз."))
                return
            QMessageBox.information(self, _T("Прошивка"), _T("Плати в режимі прошивки не видно. Затисніть BOOT, "
                                                            "підключіть USB і відпустіть кнопку."))
            return
        if QMessageBox.warning(self, _T("Прошивка"), _TF('Записати {0}? Усе на платі буде стерто.', os.path.basename(src)),
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) \
                != QMessageBox.StandardButton.Yes:
            return
        if self.chk_flash_setup.isChecked():
            self._flow_begin("flashing", src)
        self._flash_go(src)

    def _flash_go(self, src):
        if src.lower().endswith(".zip"):
            self._log(_T("Розпакування архіву…"), "sys")
            self.lbl_stage.setText(_T("Розпакування…"))
            self.btn_flash.setEnabled(False)

            def unpacked(folder):
                img, notes = fl.check_image(folder, self.info.get("board", ""))
                if not img:
                    self.btn_flash.setEnabled(True)
                    self._log(_T("В архіві немає update.img"), "err")
                    self._flow_end()
                    return
                self._run_tool(img)
            self.jobs.run(fl.extract_zip, src, ok=unpacked,
                          fail=lambda e: (self._log(e, "err"), self.btn_flash.setEnabled(True), self._flow_end()))
        else:
            self._run_tool(src)

    def _run_tool(self, img):
        self.parser = fl.ProgressParser()
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(os.path.dirname(self._tool))
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._tool_output)
        self.proc.finished.connect(self._tool_done)
        args = ["uf", img]
        prog = self._tool
        if not getattr(self, "_flash_acc", True):
            args = [self._tool] + args
            prog = "pkexec"
        self._log(f"$ {prog} {' '.join(args)}", "sys")
        self.btn_flash.setEnabled(False)
        self.btn_flash_stop.setEnabled(True)
        self.bar.setValue(0)
        self.timer.start()
        self.proc.start(prog, args)

    def _tool_output(self):
        data = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        if self.parser.feed(data):
            self.bar.setValue(self.parser.percent)
            self.lbl_stage.setText(self.parser.stage)
        for line in data.replace("\r", "\n").split("\n"):
            if line.strip() and "%)" not in line:
                self._log(line.strip(), "rx")
        if self.parser.prompt and self.proc:
            self.parser.prompt = False
            self.proc.write(b"Q\n")          # інтерактивний запит «Rescan/Quit» — виходимо, а не зависаємо

    def _tool_done(self, code, _status):
        ok = code == 0 and self.parser.success and not self.parser.errors
        self.btn_flash.setEnabled(True)
        self.btn_flash_stop.setEnabled(False)
        self.proc = None
        if ok:
            self.bar.setValue(100)
            self.lbl_stage.setText(_T("Готово ✅"))
            self._log(_T("Прошивку записано. Плата перезавантажується — за ~20 с з'явиться по USB."), "ok")
            self._auto_tried.clear()
            self._time_set_once = False
            if self._flow or self.chk_flash_setup.isChecked():
                self._flow_begin("wait_boot", self._flow_src)
                self.lbl_stage.setText(_T("Готово ✅ · чекаю, поки плата завантажиться…"))
                self.notify.emit(_T("Luckfox прошито"), _T("Плата перезавантажується — далі налаштування"), "success")
                self._flow_timeout(240, _T("Плата не з'явилась по USB за 4 хв після прошивки. Перевірте кабель "
                                           "(порт даних) і перепідключіть її — налаштувати можна кнопкою на вкладці "
                                           "«Перше налаштування»."))
            else:
                self.notify.emit(_T("Luckfox прошито"), _T("Плата перезавантажується"), "success")
        else:
            why = fl.explain(self.parser.errors) or (self.parser.errors[-1] if self.parser.errors else
                                                     _TF('код {0}', code))
            self.lbl_stage.setText(_T("Помилка"))
            self._flow_end()
            self._log(_TF('Прошивка не вдалась: {0}', why), "err")
            self.notify.emit(_T("Прошивка не вдалась"), why, "alert")

    def _flash_btn_text(self):
        self.btn_flash.setText(_T("Прошити й налаштувати") if self.chk_flash_setup.isChecked() else _T("Прошити"))

    def _flow_begin(self, stage, src=""):
        self._flow = stage
        self._flow_src = src or self._flow_src
        self._flow_token += 1
        self.timer.start()
        self.btn_flash.setEnabled(False)
        self.btn_flash_stop.setEnabled(True)

    def _flow_end(self):
        self._flow = None
        self._flow_token += 1
        if not self.proc:
            self.btn_flash.setEnabled(True)
            self.btn_flash_stop.setEnabled(False)
            if not self.isVisible():
                self.timer.stop()

    def _flow_timeout(self, sec, message):
        token, stage = self._flow_token, self._flow

        def check():
            if self._flow == stage and self._flow_token == token:
                self._flow_end()
                self.lbl_stage.setText(_T("Зупинено"))
                self._log(message, "warn")
                self.notify.emit(_T("Linux-плата"), message, "warn")
        QTimer.singleShot(int(sec * 1000), check)

    def stop_flash(self):
        if not self.proc and self._flow:          # ще чекаємо на плату — просто скасувати сценарій
            self._flow_end()
            self.lbl_stage.setText(_T("Скасовано"))
            self._log(_T("Сценарій «прошити й налаштувати» скасовано"), "warn")
            return
        if self.proc and QMessageBox.warning(self, _T("Зупинити"), _T("Перервати запис? Плата не завантажиться, доки "
                                                                     "її не прошити знову (Maskrom лишається)."),
                                             QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) \
                == QMessageBox.StandardButton.Yes:
            self.proc.kill()

    # ================================================================ Консоль і файли
    def _build_console(self):
        w = QWidget()
        self.box_console = w
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        self.console = LogView(max_lines=5000)
        self.console.setFont(mono_font())
        v.addWidget(self.console, 1)
        h = QHBoxLayout()
        self.ed_cmd = HistoryLineEdit()
        self.ed_cmd.setPlaceholderText(_T("команда на платі (виконується як root), Enter — запуск"))
        self.ed_cmd.setFont(mono_font())
        self.ed_cmd.returnPressed.connect(self.run_cmd)
        h.addWidget(self.ed_cmd, 1)
        quick = QComboBox()
        quick.addItem(_T("Швидкі команди…"), "")
        for label, cmd in ((_T("Журнал ядра"), "dmesg | tail -40"), (_T("Процеси"), "top -b -n1 | head -25"),
                           (_T("Пам'ять і диск"), "free -m; df -h"), ("I2C-4", "i2cdetect -y 4"),
                           (_T("Сервіси"), "ls /etc/init.d"), (_T("USB-пристрої"), "cat /sys/kernel/debug/usb/devices 2>/dev/null | grep -E 'Product|Vendor' || ls /sys/bus/usb/devices"),
                           (_T("Температура"), "cat /sys/class/thermal/thermal_zone0/temp")):
            quick.addItem(label, cmd)
        quick.activated.connect(lambda i: (self.ed_cmd.setText(quick.itemData(i)), quick.setCurrentIndex(0),
                                           self.run_cmd()) if quick.itemData(i) else None)
        h.addWidget(quick)
        v.addLayout(h)
        b_up = PushButton(FIF.SHARE, _T("Надіслати файл на плату…"))
        b_up.clicked.connect(self.upload)
        b_down = PushButton(FIF.DOWNLOAD, _T("Забрати файл з плати…"))
        b_down.clicked.connect(self.download)
        b_off = PushButton(FIF.POWER_BUTTON, _T("Вимкнути"))
        b_off.clicked.connect(self.poweroff)
        v.addLayout(_row(b_up, b_down, b_off))
        return w

    def run_cmd(self):
        cmd = self.ed_cmd.text().strip()
        if not cmd or not self.link:
            return
        self.ed_cmd.add_to_history(cmd)
        self.ed_cmd.clear()
        self.console.log(f"# {cmd}", "sys")
        link = self.link

        def show(res):
            out, code = res
            if out.strip():
                self.console.log(out.rstrip("\n"), "rx", stamp=False)
            if code:
                self.console.log(_TF('код {0}', code), "err")
        self.jobs.run(link.run, cmd, 120, ok=show, fail=lambda e: self.console.log(e, "err"))

    def upload(self):
        if not self.link:
            return
        p, _ = QFileDialog.getOpenFileName(self, _T("Файл для плати"))
        if not p:
            return
        dst, ok = QInputDialog.getText(self, _T("Куди"), _T("Шлях на платі:"), text=f"/root/{os.path.basename(p)}")
        if not ok or not dst:
            return
        with open(p, "rb") as f:
            data = f.read()
        mode = 0o755 if os.access(p, os.X_OK) else 0o644
        self._do(_TF('Надсилання {0}', os.path.basename(p)), lambda link: link.push(data, dst, mode), then_refresh=False,
                 ok_msg=_TF('{0} → {1} ({2} байт)', os.path.basename(p), dst, len(data)))

    def download(self):
        if not self.link:
            return
        src, ok = QInputDialog.getText(self, _T("Файл з плати"), _T("Шлях на платі:"), text="/etc/luckfox.cfg")
        if not ok or not src:
            return
        p, _ = QFileDialog.getSaveFileName(self, _T("Зберегти як"), os.path.basename(src))
        if not p:
            return
        link = self.link

        def save(data):
            with open(p, "wb") as f:
                f.write(data)
            self._log(_TF('{0} → {1} ({2} байт)', src, p, len(data)), "ok")
        self.jobs.run(link.pull, src, ok=save, fail=lambda e: self._log(e, "err"))

    def reboot(self, ask=True):
        if not self.link:
            return
        if ask and QMessageBox.question(self, _T("Перезавантаження"), _T("Перезавантажити плату?")) \
                != QMessageBox.StandardButton.Yes:
            return
        link = self.link
        self.disconnect_board()
        self._auto_tried.clear()
        self._time_set_once = False
        self.jobs.run(lambda: link.run("sync; (sleep 1; reboot) >/dev/null 2>&1 &", 10),
                      ok=lambda _: self._log(_T("Плата перезавантажується (~20 с)"), "sys"),
                      fail=lambda e: self._log(e, "warn"))

    def poweroff(self):
        if not self.link or QMessageBox.question(self, _T("Вимкнення"), _T("Вимкнути плату?")) \
                != QMessageBox.StandardButton.Yes:
            return
        link = self.link
        self.disconnect_board()
        self.jobs.run(lambda: link.run("sync; (sleep 1; poweroff) >/dev/null 2>&1 &", 10),
                      ok=lambda _: self._log(_T("Плату вимкнено"), "sys"), fail=lambda e: self._log(e, "warn"))

    # ================================================================ інтеграція з іншими розділами
    def _ssh_profile_for_board(self):
        if isinstance(self.link, SshLink):
            return self.link.profile_name
        from ssh import profiles_io
        ip = self._board_ip()
        for name, p in profiles_io.load_profiles().items():
            if p.get("host") == ip:
                return name
        return self.create_profile(quiet=True)

    def open_in_ssh(self):
        name = self._ssh_profile_for_board()
        if name:
            self.open_ssh.emit(name)

    def open_board_serial(self):
        name = self._ssh_profile_for_board()
        if name:
            self.open_serial.emit(name)

    def open_board_camera(self):
        self.open_camera.emit(f"{self.info.get('board', 'Luckfox')} CSI", f"rtsp://{self._board_ip()}/live/0")

    # ================================================================ інше
    def status_text(self):
        if self.info:
            return f"{self.info.get('board')} · {self.link.label if self.link else ''}"
        run = [d for d in self.devices if d.mode == "run"]
        if run:
            return _T("Luckfox підключено по USB")
        if any(d.mode == "flash" for d in self.devices):
            return _T("Rockchip у режимі прошивки")
        return ""

    def busy(self):
        return self.proc is not None

    def shutdown(self):
        self.timer.stop()
        if self.proc:
            self.proc.kill()
            self.proc.waitForFinished(2000)
        if self.link:
            self.link.close()
        self.jobs.wait_all(2000)
