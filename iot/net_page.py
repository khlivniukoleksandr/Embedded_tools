"""Вкладки мережевих утиліт для розділу «IoT і мережа»: пошук пристроїв, порти, ping/трасування, Wake-on-LAN."""
from core.i18n import _T, _TF
import subprocess
import threading
import time
import webbrowser

from PyQt6 import sip
from PyQt6.QtCore import QThread, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QMenu, QProgressBar, QSplitter, QStackedWidget, QTableWidgetItem,
                             QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, BodyLabel, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PrimaryPushButton, PushButton, SpinBox, ToolButton)

from core.app_settings import settings
from core.charts import LineChart
from core.ui import Card, EmptyState, LogView, StatusBadge, copy_text, kind_color, mono_font, set_secondary
from . import netutils as nu


class StreamJob(QThread):
    """Фонова робота з потоковими результатами: fn(emit_item, emit_progress, stopped) → результат."""
    item = pyqtSignal(object)
    progress = pyqtSignal(int, int)
    done = pyqtSignal(object)
    fail = pyqtSignal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def stopped(self):
        return self._stop.is_set()

    def run(self):
        try:
            self.done.emit(self.fn(self.item.emit, self.progress.emit, self.stopped))
        except Exception as e:
            self.fail.emit(str(e) or type(e).__name__)


def _tbl(cols, stretch):
    from .page import _tbl as t
    return t(cols, stretch)


def _it(text, color=None, data=None):
    from .page import _it as i
    return i(text, color, data)


class _NumItem(QTableWidgetItem):
    """Комірка, що сортується за числовим ключем (IP, мс), а не як текст."""

    def __init__(self, text, key, color=None):
        super().__init__(text)
        self.key = key
        if color:
            self.setForeground(QColor(color))

    def __lt__(self, other):
        a, b = self.key, getattr(other, "key", None)
        if a is None or b is None:
            return a is not None and b is None          # порожні — в кінець
        return a < b


def _rtt_color(ms):
    if ms is None:
        return kind_color("err")
    return kind_color("ok") if ms < 30 else kind_color("warn") if ms < 150 else kind_color("err")


class NetTools:
    """Будує вкладки й тримає стан; вкладки додає IotPage."""

    def __init__(self, page):
        self.page = page
        self.jobs = set()
        self._oui = None
        self.ping_job = None

    # ------------------------------------------------------------ спільне
    def oui(self):
        if self._oui is None:
            self._oui = nu.OuiDb()
        return self._oui

    def _start(self, fn, item=None, progress=None, done=None, fail=None):
        j = StreamJob(fn)
        for sig, cb in ((j.item, item), (j.progress, progress), (j.done, done), (j.fail, fail)):
            if cb:
                sig.connect(cb)
        self.jobs.add(j)
        j.finished.connect(lambda j=j: self.jobs.discard(j))
        j.start()
        return j

    def _go(self, idx):
        self.page.tabs.setCurrentIndex(self.page.tabs.indexOf(idx))

    # ================================================================ пошук пристроїв
    def build_scan(self):
        w = QWidget()
        self.tab_scan = w
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        row = QHBoxLayout()
        row.addWidget(BodyLabel(_T("Мережа:")))
        self.sc_net = EditableComboBox()
        self.sc_net.setMinimumWidth(260)
        self.sc_net.setToolTip(_T("Підмережа (192.168.1.0/24), діапазон (192.168.1.10-60) або одна адреса"))
        row.addWidget(self.sc_net)
        b_ref = ToolButton(FIF.SYNC)
        b_ref.setToolTip(_T("Оновити список мереж ПК"))
        b_ref.clicked.connect(self._fill_nets)
        row.addWidget(b_ref)
        self.sc_btn = PrimaryPushButton(FIF.SEARCH, _T("Знайти пристрої"))
        self.sc_btn.clicked.connect(self._scan_toggle)
        row.addWidget(self.sc_btn)
        self.sc_filter = LineEdit()
        self.sc_filter.setPlaceholderText(_T("Фільтр: ip, виробник, тип…"))
        self.sc_filter.textChanged.connect(self._sc_apply_filter)
        row.addWidget(self.sc_filter, 1)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.sc_prog = QProgressBar()
        self.sc_prog.setMaximumHeight(8)
        self.sc_prog.setTextVisible(False)
        row2.addWidget(self.sc_prog, 1)
        self.sc_chip = StatusBadge("", "neutral")
        row2.addWidget(self.sc_chip)
        lay.addLayout(row2)
        self.sc_tbl = _tbl([_T("IP"), _T("Ім'я"), "MAC", _T("Виробник"), _T("Тип"), _T("Відгук"), _T("Порти")], 3)
        self.sc_tbl.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sc_tbl.customContextMenuRequested.connect(self._sc_menu)
        self.sc_tbl.doubleClicked.connect(lambda *_: self._sc_ports())
        self.sc_tbl.setSortingEnabled(True)
        # до першого пошуку — підказка з кнопкою замість порожньої таблиці
        self.sc_empty = EmptyState(FIF.WIFI, _T("Пристроїв ще не шукали"),
                                   _T("Програма опитає вибрану мережу (ping і TCP), візьме MAC з ARP-кешу й покаже IP, "
                                      "ім'я, виробника та відкриті порти. Скануйте лише свої мережі."), _T("Знайти пристрої"))
        self.sc_empty.action_clicked.connect(self._scan_toggle)
        self.sc_stack = QStackedWidget()
        self.sc_stack.addWidget(self.sc_empty)
        self.sc_stack.addWidget(self.sc_tbl)
        model = self.sc_tbl.model()
        for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            sig.connect(self._sc_sync_empty)
        lay.addWidget(self.sc_stack, 1)
        row3 = QHBoxLayout()
        for ic, text, fn in ((FIF.SEARCH, _T("Порти"), self._sc_ports), (FIF.MARKET, _T("Ping"), self._sc_ping),
                             (FIF.COMMAND_PROMPT, _T("SSH"), self._sc_ssh), (FIF.GLOBE, _T("Браузер"), self._sc_browser),
                             (FIF.POWER_BUTTON, _T("У Wake-on-LAN"), self._sc_wol), (FIF.COPY, _T("Копіювати"), self._sc_copy)):
            b = PushButton(ic, text)
            b.clicked.connect(fn)
            row3.addWidget(b)
        row3.addStretch()
        self.sc_oui_lbl = set_secondary(CaptionLabel(""))
        row3.addWidget(self.sc_oui_lbl)
        self.sc_oui_btn = PushButton(FIF.DOWNLOAD, _T("База виробників"))
        self.sc_oui_btn.setToolTip(_T("Завантажити повну базу виробників за MAC (nmap, ~1 МБ) — інакше лише вбудована "
                                      "для плат і IoT або системна"))
        self.sc_oui_btn.clicked.connect(self._download_oui)
        row3.addWidget(self.sc_oui_btn)
        lay.addLayout(row3)
        self.sc_hosts = {}
        self.sc_job = None
        self._fill_nets()
        self._sc_set_state(False, _T("Натисніть «Знайти пристрої»"))
        QTimer.singleShot(0, self._show_oui_source)
        return w

    def _sc_sync_empty(self, *_):
        if sip.isdeleted(self.sc_stack):     # модель таблиці скидається й під час закриття вікна
            return
        self.sc_stack.setCurrentWidget(self.sc_tbl if self.sc_tbl.rowCount() else self.sc_empty)

    def _show_oui_source(self):
        if sip.isdeleted(self.sc_oui_lbl):      # вікно закрили до того, як спрацював відкладений виклик
            return
        db = self.oui()
        src = _T("вбудована") if db.source == "builtin" else ("nmap" if "nmap" in db.source else db.source)
        self.sc_oui_lbl.setText(_TF("Виробники: {0} ({1})", f"{len(db):,}".replace(",", " "), src))

    def _fill_nets(self):
        cur = self.sc_net.currentText()
        self.sc_net.clear()
        nets = nu.local_networks()
        # спершу звичайні мережі, потім USB-мережі плат і VPN
        nets.sort(key=lambda n: (n[2].prefixlen < 22, str(n[2]).startswith(("172.32.", "100.64.")), n[0]))
        for name, ip, net in nets:
            label = str(net) if net.prefixlen >= 22 else str(nu.ipaddress.ip_network(f"{ip}/24", strict=False))
            self.sc_net.addItem(label)
        last = settings.get("net_scan_last") or ""
        if cur:
            self.sc_net.setText(cur)
        elif last and not self.sc_net.count():
            self.sc_net.setText(last)

    def _sc_set_state(self, running, text=""):
        self.sc_btn.setText(_T("Зупинити") if running else _T("Знайти пристрої"))
        self.sc_btn.setIcon(FIF.CLOSE if running else FIF.SEARCH)
        self.sc_chip.set(text, "ok" if running else "dim")
        self.sc_chip.setVisible(bool(text))      # без тексту бейдж показав би самотню крапку

    def _scan_toggle(self):
        if self.sc_job and self.sc_job.isRunning():
            self.sc_job.stop()
            return
        text = self.sc_net.currentText().strip()
        try:
            targets = nu.parse_targets(text)
        except ValueError as e:
            self.sc_chip.set(_TF("Не та мережа: {0}", e), "err")
            return
        settings.put(net_scan_last=text)
        self.sc_tbl.setSortingEnabled(False)
        self.sc_tbl.setRowCount(0)
        self.sc_hosts = {}
        self.sc_prog.setRange(0, len(targets))
        self.sc_prog.setValue(0)
        self._sc_set_state(True, _TF("Перевіряю {0} адрес…", len(targets)))
        oui = self.oui()
        self.sc_job = self._start(
            lambda item, prog, stopped: nu.discover(targets, on_host=item, on_progress=prog, stop=stopped, oui=oui),
            item=self._sc_add, progress=lambda d, t: self.sc_prog.setValue(d),
            done=self._sc_done, fail=lambda e: self._sc_set_state(False, _TF("Помилка: {0}", e)))

    def _sc_add(self, h):
        r = self.sc_tbl.rowCount()
        self.sc_tbl.insertRow(r)
        self.sc_hosts[h["ip"]] = h
        ip_item = _NumItem(h["ip"] + ("  (" + _T("цей ПК") + ")" if h.get("self") else ""),
                           tuple(int(x) for x in h["ip"].split(".")))
        ip_item.setData(Qt.ItemDataRole.UserRole, h["ip"])
        self.sc_tbl.setItem(r, 0, ip_item)
        self.sc_tbl.setItem(r, 1, _it(h.get("name", "")))
        self.sc_tbl.setItem(r, 2, _it(h.get("mac", "")))
        vendor = h.get("vendor", "")
        hot = any(k in vendor for k in ("Espressif", "Raspberry", "Seeed", "Tuya", "Nordic", "Silicon Labs"))
        self.sc_tbl.setItem(r, 3, _it(vendor, kind_color("ok") if hot else None))
        self.sc_tbl.setItem(r, 4, _it(h.get("kind", "")))
        rtt = h.get("rtt")
        self.sc_tbl.setItem(r, 5, _NumItem(f"{rtt:.0f} ms" if rtt is not None else "—", rtt, _rtt_color(rtt)))
        self.sc_tbl.setItem(r, 6, _it(", ".join(f"{p} {nu.COMMON_PORTS.get(p, '')}".strip() for p in h["ports"])))
        self.sc_tbl.item(r, 2).setFont(mono_font())

    def _sc_done(self, hosts):
        self.sc_tbl.setSortingEnabled(True)
        self.sc_tbl.sortItems(0, Qt.SortOrder.AscendingOrder)
        self.sc_prog.setValue(self.sc_prog.maximum())
        n_iot = sum(1 for h in hosts if any(k in h.get("vendor", "") for k in ("Espressif", "Raspberry")))
        self._sc_set_state(False, _TF("Знайдено пристроїв: {0}", len(hosts)) +
                           (_TF(" · плат ESP/RPi: {0}", n_iot) if n_iot else ""))
        self._sc_apply_filter()

    def _sc_apply_filter(self):
        q = self.sc_filter.text().strip().lower()
        for r in range(self.sc_tbl.rowCount()):
            txt = " ".join(self.sc_tbl.item(r, c).text().lower() for c in range(7) if self.sc_tbl.item(r, c))
            self.sc_tbl.setRowHidden(r, bool(q) and q not in txt)

    def _sc_cur(self):
        r = self.sc_tbl.currentRow()
        if r < 0 or not self.sc_tbl.item(r, 0):
            return None
        return self.sc_hosts.get(self.sc_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole))

    def _sc_menu(self, pos):
        h = self._sc_cur()
        if not h:
            return
        m = QMenu(self.sc_tbl)
        m.addAction(_T("🚪 Сканувати порти"), self._sc_ports)
        m.addAction(_T("📈 Ping із графіком"), self._sc_ping)
        m.addAction(_T("🧭 Трасування"), lambda: (self._sc_ping(), self._trace()))
        m.addSeparator()
        m.addAction(_T("🖥 Підключитись по SSH…"), self._sc_ssh)
        m.addAction(_T("🌐 Відкрити в браузері"), self._sc_browser)
        if h.get("mac"):
            m.addAction(_T("⏰ Додати у Wake-on-LAN"), self._sc_wol)
        m.addSeparator()
        m.addAction(_T("📋 Копіювати IP"), lambda: copy_text(h["ip"]))
        if h.get("mac"):
            m.addAction(_T("📋 Копіювати MAC"), lambda: copy_text(h["mac"]))
        m.exec(self.sc_tbl.viewport().mapToGlobal(pos))

    def _sc_ports(self):
        h = self._sc_cur()
        if h:
            self.pt_host.setText(h["ip"])
            self._go(self.tab_ports)
            self._ports_toggle()

    def _sc_ping(self):
        h = self._sc_cur()
        if h:
            self.pg_host.setText(h["ip"])
            self._go(self.tab_ping)
            if not (self.ping_job and self.ping_job.isRunning()):
                self._ping_toggle()

    def _sc_ssh(self):
        h = self._sc_cur()
        if h:
            self.page.request_ssh(h["ip"], (h.get("name") or "").split(".")[0])

    def _sc_browser(self):
        h = self._sc_cur()
        if not h:
            return
        ports = h.get("ports") or []
        if 443 in ports and 80 not in ports:
            url = f"https://{h['ip']}/"
        else:
            p = next((p for p in (80, 8080, 81, 8123, 3000, 5000) if p in ports), 80)
            url = f"http://{h['ip']}" + ("" if p == 80 else f":{p}") + "/"
        webbrowser.open(url)

    def _sc_wol(self):
        h = self._sc_cur()
        if h and h.get("mac"):
            self.wol_name.setText(h.get("name") or h.get("vendor") or h["ip"])
            self.wol_mac.setText(h["mac"])
            self.wol_ip.setText(h["ip"])
            self._go(self.tab_wol)

    def _sc_copy(self):
        rows = []
        for r in range(self.sc_tbl.rowCount()):
            if not self.sc_tbl.isRowHidden(r):
                rows.append("\t".join(self.sc_tbl.item(r, c).text() if self.sc_tbl.item(r, c) else ""
                                      for c in range(7)))
        copy_text("\n".join(rows))

    def _download_oui(self):
        self.sc_oui_btn.setEnabled(False)
        self.sc_oui_lbl.setText(_T("Завантаження…"))

        def ok(_path):
            self._oui = None
            if sip.isdeleted(self.sc_oui_lbl):
                return
            self._show_oui_source()
            self.sc_oui_btn.setEnabled(True)
            # уже знайдені пристрої — перерахувати виробників
            db = self.oui()
            for r in range(self.sc_tbl.rowCount()):
                mac = self.sc_tbl.item(r, 2).text() if self.sc_tbl.item(r, 2) else ""
                if mac:
                    self.sc_tbl.item(r, 3).setText(db.vendor(mac))

        def fail(e):
            if sip.isdeleted(self.sc_oui_lbl):
                return
            self.sc_oui_lbl.setText(_TF("Не вдалося: {0}", e))
            self.sc_oui_btn.setEnabled(True)
        self._start(lambda item, prog, stopped: nu.download_oui(), done=ok, fail=fail)

    # ================================================================ порти
    def build_ports(self):
        w = QWidget()
        self.tab_ports = w
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        row = QHBoxLayout()
        row.addWidget(BodyLabel(_T("Вузол:")))
        self.pt_host = LineEdit()
        self.pt_host.setPlaceholderText("192.168.1.50 / esp32.local")
        self.pt_host.returnPressed.connect(self._ports_toggle)
        row.addWidget(self.pt_host, 1)
        row.addWidget(BodyLabel(_T("Порти:")))
        self.pt_ports = EditableComboBox()
        for p in ("common", "1-1024", "1-65535", "22,80,443,1883,8080", "8000-9000"):
            self.pt_ports.addItem(p)
        self.pt_ports.setText("common")
        self.pt_ports.setToolTip(_T("common — типові для заліза й IoT; або список і діапазони: 22,80,8000-8100"))
        row.addWidget(self.pt_ports, 1)
        self.pt_banner = CheckBox(_T("Банери"))
        self.pt_banner.setChecked(True)
        self.pt_banner.setToolTip(_T("Прочитати привітання сервісу (версія SSH, HTTP Server тощо)"))
        row.addWidget(self.pt_banner)
        self.pt_btn = PrimaryPushButton(FIF.PLAY, _T("Сканувати"))
        self.pt_btn.clicked.connect(self._ports_toggle)
        row.addWidget(self.pt_btn)
        lay.addLayout(row)
        self.pt_prog = QProgressBar()
        self.pt_prog.setMaximumHeight(8)
        self.pt_prog.setTextVisible(False)
        lay.addWidget(self.pt_prog)
        self.pt_chip = StatusBadge("", "neutral")
        self.pt_chip.set(_T("Скануйте лише свої пристрої й мережі"), "dim")
        lay.addWidget(self.pt_chip, 0, Qt.AlignmentFlag.AlignLeft)
        self.pt_tbl = _tbl([_T("Порт"), _T("Сервіс"), _T("Відповідь сервісу")], 2)
        self.pt_tbl.doubleClicked.connect(self._pt_open)
        lay.addWidget(self.pt_tbl, 1)
        self.pt_job = None
        return w

    def _ports_toggle(self):
        if self.pt_job and self.pt_job.isRunning():
            self.pt_job.stop()
            return
        host = self.pt_host.text().strip()
        if not host:
            return
        try:
            ports = nu.parse_ports(self.pt_ports.currentText())
        except ValueError as e:
            self.pt_chip.set(_TF("Не той список портів: {0}", e), "err")
            return
        self.pt_tbl.setRowCount(0)
        self.pt_prog.setRange(0, len(ports))
        self.pt_prog.setValue(0)
        self.pt_btn.setText(_T("Зупинити"))
        self.pt_btn.setIcon(FIF.CLOSE)
        self.pt_chip.set(_TF("{0}: перевіряю {1} портів…", host, len(ports)), "ok")
        banner = self.pt_banner.isChecked()
        t0 = time.time()

        def work(item, prog, stopped):
            try:
                ip = nu.socket.gethostbyname(host)
            except OSError as e:
                raise RuntimeError(_TF("не вдалося знайти {0}: {1}", host, e))

            def cb(done, total, it):
                if done % 32 == 0 or done == total:
                    prog(done, total)
                if it:
                    item(it)
            big = len(ports) > 2000
            return nu.scan_ports(ip, ports, timeout=0.35 if big else 0.6, workers=256 if big else 128,
                                 on_result=cb, stop=stopped, banner=banner)

        def add(it):
            port, svc, ban = it
            r = self.pt_tbl.rowCount()
            self.pt_tbl.insertRow(r)
            pit = _NumItem(str(port), port, kind_color("ok"))
            pit.setData(Qt.ItemDataRole.UserRole, port)
            self.pt_tbl.setItem(r, 0, pit)
            self.pt_tbl.setItem(r, 1, _it(svc))
            self.pt_tbl.setItem(r, 2, _it(ban))

        def done(found):
            self.pt_btn.setText(_T("Сканувати"))
            self.pt_btn.setIcon(FIF.PLAY)
            self.pt_prog.setValue(self.pt_prog.maximum())
            self.pt_chip.set(_TF("{0}: відкрито {1} з {2} · {3:.1f} с", host, len(found), len(ports), time.time() - t0),
                             "ok" if found else "dim")
            self.pt_tbl.sortItems(0, Qt.SortOrder.AscendingOrder)

        def fail(e):
            self.pt_btn.setText(_T("Сканувати"))
            self.pt_btn.setIcon(FIF.PLAY)
            self.pt_chip.set(e, "err")
        self.pt_job = self._start(work, item=add, progress=lambda d, t: self.pt_prog.setValue(d), done=done,
                                  fail=fail)

    def _pt_open(self, idx):
        r = idx.row()
        port = self.pt_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        host = self.pt_host.text().strip()
        if port in (22,):
            self.page.request_ssh(host, "")
        elif port in (80, 81, 8080, 8081, 8123, 3000, 5000, 9000, 443, 8443):
            webbrowser.open(f"{'https' if port in (443, 8443) else 'http'}://{host}:{port}/")
        elif port == 554:
            copy_text(f"rtsp://{host}:554/")

    # ================================================================ ping / трасування
    def build_ping(self):
        w = QWidget()
        self.tab_ping = w
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        row = QHBoxLayout()
        row.addWidget(BodyLabel(_T("Вузол:")))
        self.pg_host = LineEdit()
        self.pg_host.setPlaceholderText("192.168.1.1 / 8.8.8.8 / raspberrypi.local")
        self.pg_host.setText(settings.get("net_ping_host") or "")
        self.pg_host.returnPressed.connect(self._ping_toggle)
        row.addWidget(self.pg_host, 1)
        row.addWidget(BodyLabel(_T("Інтервал, с:")))
        self.pg_int = SpinBox()
        self.pg_int.setRange(1, 60)
        self.pg_int.setValue(1)
        row.addWidget(self.pg_int)
        self.pg_btn = PrimaryPushButton(FIF.PLAY, _T("Ping"))
        self.pg_btn.clicked.connect(self._ping_toggle)
        row.addWidget(self.pg_btn)
        self.tr_btn = PushButton(FIF.GLOBE, _T("Трасування"))
        self.tr_btn.clicked.connect(self._trace)
        row.addWidget(self.tr_btn)
        lay.addLayout(row)
        self.pg_stats = QLabel("")
        self.pg_stats.setFont(mono_font())
        lay.addWidget(self.pg_stats)
        split = QSplitter(Qt.Orientation.Vertical)
        self.pg_chart = LineChart(_T("Час відповіді"), "ms", "#38bdf8", y_min=0, decimals=1, agg="max",
                                  thresholds=[(100, "#f59e0b", "100 ms")], min_height=200)
        split.addWidget(self.pg_chart)
        bottom = QSplitter()
        self.pg_log = LogView(max_lines=2000)
        self.pg_log.setPlaceholderText(_T("Відповіді ping з'являться тут."))
        bottom.addWidget(self.pg_log)
        self.tr_tbl = _tbl([_T("Крок"), _T("Адреса"), _T("Ім'я"), _T("Час")], 2)
        bottom.addWidget(self.tr_tbl)
        bottom.setSizes([400, 500])
        split.addWidget(bottom)
        split.setSizes([260, 260])
        lay.addWidget(split, 1)
        self.pg_points = []
        self.pg_stat = nu.PingStats()
        self.tr_job = None
        return w

    def _ping_toggle(self):
        if self.ping_job and self.ping_job.isRunning():
            self.ping_job.stop()
            return
        host = self.pg_host.text().strip()
        if not host:
            return
        settings.put(net_ping_host=host)
        self.pg_points = []
        self.pg_stat = nu.PingStats()
        self.pg_btn.setText(_T("Стоп"))
        self.pg_btn.setIcon(FIF.CLOSE)
        self.pg_log.clear()
        interval = self.pg_int.value()

        def work(item, prog, stopped):
            n = 0
            while not stopped():
                t0 = time.time()
                rtt = nu.ping(host, 1.0 if interval <= 1 else 2.0)
                n += 1
                item((time.time(), n, rtt, host))
                while not stopped() and time.time() - t0 < interval:
                    time.sleep(0.05)

        def done(_r):
            self.pg_btn.setText(_T("Ping"))
            self.pg_btn.setIcon(FIF.PLAY)
            self._ping_stats(final=True)
        self.ping_job = self._start(work, item=self._ping_point, done=done,
                                    fail=lambda e: (self.pg_log.log(e), done(None)))

    def _ping_point(self, p):
        ts, n, rtt, host = p
        self.pg_stat.add(rtt)
        self.pg_points.append((ts, rtt))
        self.pg_points = self.pg_points[-3600:]
        t0 = self.pg_points[0][0]
        self.pg_chart.set_data(self.pg_points, t0, max(ts, t0 + 30))
        line = (_TF("#{0} {1}: {2:.1f} ms", n, host, rtt) if rtt is not None else _TF("#{0} {1}: немає відповіді", n, host))
        self.pg_log.log(line, "ok" if rtt is not None else "err")
        self._ping_stats()

    def _ping_stats(self, final=False):
        s = self.pg_stat.summary()
        if not s:
            return
        f = lambda v: "—" if v is None else f"{v:.1f}"  # noqa: E731
        self.pg_stats.setText(_TF("надіслано {0} · втрачено {1} ({2:.0f}%) · мін {3} · сер {4} · макс {5} · джитер {6} ms",
                                  s["sent"], s["lost"], s["loss"], f(s["min"]), f(s["avg"]), f(s["max"]), f(s["jitter"])))
        self.pg_stats.setStyleSheet(f"color:{kind_color('err') if s['loss'] > 5 else ''};")

    def _trace(self):
        if self.tr_job and self.tr_job.isRunning():
            self.tr_job.stop()
            return
        host = self.pg_host.text().strip()
        if not host:
            return
        cmd = nu.traceroute_cmd(host)
        if not cmd:
            self.pg_log.log(_T("Немає traceroute/tracepath — встановіть пакет iputils-tracepath або traceroute"))
            return
        self.tr_tbl.setRowCount(0)
        self.tr_btn.setText(_T("Зупинити трасування"))
        self.tr_btn.setIcon(FIF.CLOSE)

        def work(item, prog, stopped):
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 env=dict(nu.os.environ, LC_ALL="C", LANG="C"), creationflags=nu._NO_WINDOW,
                                 errors="replace")
            seen = set()
            names = {}
            try:
                for line in p.stdout:
                    if stopped():
                        break
                    hop = nu.parse_hop(line)
                    if hop:
                        seen.add(hop[0])
                        if hop[1] and hop[1] not in names:
                            names[hop[1]] = nu.reverse_name(hop[1], 0.8)
                        item(hop + (names.get(hop[1], ""),))
            finally:
                if p.poll() is None:
                    p.kill()
            return len(seen)

        def add(h):
            n, ip, ms, name = h
            r = next((i for i in range(self.tr_tbl.rowCount()) if self.tr_tbl.item(i, 0).text() == str(n)), None)
            if r is not None:                       # той самий крок ще раз (tracepath) — лишаємо кращий час
                old = self.tr_tbl.item(r, 3).data(Qt.ItemDataRole.UserRole)
                if ip is None or (old is not None and ms is not None and old <= ms):
                    return
            else:
                r = self.tr_tbl.rowCount()
                self.tr_tbl.insertRow(r)
            self.tr_tbl.setItem(r, 0, _it(n))
            self.tr_tbl.setItem(r, 1, _it(ip or "*", None if ip else kind_color("dim")))
            self.tr_tbl.setItem(r, 2, _it(name))
            self.tr_tbl.setItem(r, 3, _it(f"{ms:.1f} ms" if ms is not None else "—", _rtt_color(ms) if ip else None, ms))

        def done(_n):
            self.tr_btn.setText(_T("Трасування"))
            self.tr_btn.setIcon(FIF.GLOBE)
        self.tr_job = self._start(work, item=add, done=done, fail=lambda e: (self.pg_log.log(e), done(0)))

    # ================================================================ Wake-on-LAN
    def build_wol(self):
        w = QWidget()
        self.tab_wol = w
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        card = Card()
        cl = card.body
        cl.addWidget(QLabel(_T("Увімкнути комп'ютер, NAS чи плату по мережі: у BIOS/UEFI має бути ввімкнено "
                               "Wake-on-LAN, а пристрій — під'єднаний кабелем.")))
        row = QHBoxLayout()
        self.wol_name = LineEdit()
        self.wol_name.setPlaceholderText(_T("Назва (необов'язково)"))
        row.addWidget(self.wol_name, 1)
        self.wol_mac = LineEdit()
        self.wol_mac.setPlaceholderText("AA:BB:CC:DD:EE:FF")
        self.wol_mac.setFont(mono_font())
        row.addWidget(self.wol_mac, 1)
        self.wol_ip = LineEdit()
        self.wol_ip.setPlaceholderText(_T("IP для перевірки (необов'язково)"))
        row.addWidget(self.wol_ip, 1)
        b_wake = PrimaryPushButton(FIF.POWER_BUTTON, _T("Розбудити"))
        b_wake.clicked.connect(lambda: self._wake(self.wol_mac.text(), self.wol_ip.text().strip(), self.wol_name.text()))
        row.addWidget(b_wake)
        b_save = PushButton(FIF.SAVE, _T("Зберегти"))
        b_save.clicked.connect(self._wol_save)
        row.addWidget(b_save)
        cl.addLayout(row)
        lay.addWidget(card)
        self.wol_tbl = _tbl([_T("Назва"), "MAC", "IP", _T("Стан")], 0)
        self.wol_tbl.doubleClicked.connect(lambda *_: self._wol_wake_selected())
        lay.addWidget(self.wol_tbl, 1)
        row2 = QHBoxLayout()
        b1 = PushButton(FIF.POWER_BUTTON, _T("Розбудити вибраний"))
        b1.clicked.connect(self._wol_wake_selected)
        row2.addWidget(b1)
        b2 = PushButton(FIF.UPDATE, _T("Перевірити стан"))
        b2.clicked.connect(self._wol_check)
        row2.addWidget(b2)
        b3 = PushButton(FIF.DELETE, _T("Видалити"))
        b3.clicked.connect(self._wol_delete)
        row2.addWidget(b3)
        row2.addStretch()
        lay.addLayout(row2)
        self.wol_log = LogView()
        self.wol_log.setMaximumHeight(130)
        lay.addWidget(self.wol_log)
        self._wol_fill()
        return w

    def _wol_items(self):
        return list(settings.get("wol_targets") or [])

    def _wol_fill(self):
        items = self._wol_items()
        self.wol_tbl.setRowCount(0)
        for d in items:
            r = self.wol_tbl.rowCount()
            self.wol_tbl.insertRow(r)
            self.wol_tbl.setItem(r, 0, _it(d.get("name", ""), None, d.get("mac")))
            self.wol_tbl.setItem(r, 1, _it(d.get("mac", "")))
            self.wol_tbl.setItem(r, 2, _it(d.get("ip", "")))
            self.wol_tbl.setItem(r, 3, _it("—"))

    def _wol_save(self):
        try:
            mac = nu.norm_mac(self.wol_mac.text())
        except ValueError:
            self.wol_log.log(_T("Неправильна MAC-адреса"))
            return
        items = [d for d in self._wol_items() if d.get("mac") != mac]
        items.append({"name": self.wol_name.text().strip() or mac, "mac": mac, "ip": self.wol_ip.text().strip()})
        settings.put(wol_targets=items)
        self._wol_fill()

    def _wol_delete(self):
        r = self.wol_tbl.currentRow()
        if r < 0:
            return
        mac = self.wol_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        settings.put(wol_targets=[d for d in self._wol_items() if d.get("mac") != mac])
        self._wol_fill()

    def _wol_wake_selected(self):
        r = self.wol_tbl.currentRow()
        if r >= 0:
            self._wake(self.wol_tbl.item(r, 1).text(), self.wol_tbl.item(r, 2).text(), self.wol_tbl.item(r, 0).text(), r)

    def _wake(self, mac, ip="", name="", row=None):
        try:
            sent = nu.wake(mac)
        except ValueError:
            self.wol_log.log(_T("Неправильна MAC-адреса"))
            return
        except OSError as e:
            self.wol_log.log(_TF("Не вдалося надіслати: {0}", e))
            return
        self.wol_log.log(_TF("{0}: magic packet → {1}", name or mac, ", ".join(sent)))
        if ip:
            self.wol_log.log(_TF("Чекаю, поки {0} відповість (до 2 хв)…", ip))

            def wait(item, prog, stopped):
                t0 = time.time()
                while not stopped() and time.time() - t0 < 120:
                    if nu.ping(ip, 1.0) is not None:
                        return time.time() - t0
                    time.sleep(2)
                return None

            def done(t):
                self.wol_log.log(_TF("✅ {0} прокинувся за {1:.0f} с", ip, t) if t is not None
                                         else _TF("⚠ {0} не відповів за 2 хв (можливо, ping заблоковано)", ip))
                if row is not None and row < self.wol_tbl.rowCount():
                    self.wol_tbl.setItem(row, 3, _it(_T("працює") if t is not None else _T("не відповідає"),
                                                     kind_color("ok") if t is not None else kind_color("warn")))
            self._start(wait, done=done)

    def _wol_check(self):
        rows = [(r, self.wol_tbl.item(r, 2).text()) for r in range(self.wol_tbl.rowCount())
                if self.wol_tbl.item(r, 2).text()]

        def work(item, prog, stopped):
            for r, ip in rows:
                item((r, nu.ping(ip, 1.0)))

        def upd(x):
            r, rtt = x
            self.wol_tbl.setItem(r, 3, _it(_TF("працює ({0:.0f} ms)", rtt) if rtt is not None else _T("вимкнений / не відповідає"),
                                           kind_color("ok") if rtt is not None else kind_color("dim")))
        self._start(work, item=upd)

    # ================================================================ завершення
    def shutdown(self):
        for j in list(self.jobs):
            j.stop()
        for j in list(self.jobs):
            j.wait(3000)

