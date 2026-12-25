"""Панель стану груп пристроїв + фоновий моніторинг і сповіщення.

Надійність: усі опитування — у фонових потоках з жорсткими таймаутами, пристрої опитуються ПАРАЛЕЛЬНО
(рядок з'являється одразу, щойно його пристрій відповів — повільний/вимкнений пристрій нікого не гальмує),
помилка одного пристрою не зачіпає інші, GUI оновлюється лише через сигнали, а слоти захищені try/except."""
from core.i18n import _T, _TF
import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

import paramiko
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QListWidget, QListWidgetItem
)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, PrimaryPushButton, StrongBodyLabel,
                            TransparentPushButton)
from qfluentwidgets import FluentIcon as FIF

from . import monitor_extra
from . import power_status
from . import profiles_io
from . import ssh_connect
from core.app_settings import settings
from core.theme import FONT_PX, SPACE
from core.ui import Card, SectionTitle, kind_color, set_font_px, set_secondary, theme_changed
from .menu_icons import plain

STATS_CMD = (
    "VC=$(command -v vcgencmd 2>/dev/null || ls /opt/vc/bin/vcgencmd 2>/dev/null); "
    "echo T=$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null); "
    "[ -n \"$VC\" ] && echo T2=$($VC measure_temp 2>/dev/null | tr -dc '0-9.'); "
    "echo L=$(cut -d' ' -f1 /proc/loadavg 2>/dev/null); "
    "echo D=$(df -P / 2>/dev/null | awk 'NR==2{print $5}'); "
    "echo M=$(free 2>/dev/null | awk '/Mem:/{printf \"%d\", $3*100/$2}'); "
    "echo U=$(cut -d. -f1 /proc/uptime 2>/dev/null); "
    "echo F=$(systemctl --failed --no-legend --plain 2>/dev/null | wc -l); "
    "[ -n \"$VC\" ] && { echo P=$($VC get_throttled 2>/dev/null | cut -d= -f2); "
    "echo C=$($VC measure_clock arm 2>/dev/null | cut -d= -f2); "
    "echo V=$($VC measure_volts core 2>/dev/null | tr -dc '0-9.'); }; true"
)

COLUMNS = [_T("Профіль"), "Host", _T("Статус"), _T("Пінг"), "CPU °C", "Load", _T("Диск /"), "RAM", "Uptime",
           _T("Збійні сервіси"), _T("Живлення"), _T("Оновлено")]
PRESENCE_OPTS = [(_T("10 с"), 10), (_T("30 с"), 30), (_T("1 хв"), 60), (_T("5 хв"), 300)]
METRICS_OPTS = [(_T("1 хв"), 60), (_T("2 хв"), 120), (_T("5 хв"), 300), (_T("15 хв"), 900)]

TEMP_WARN = 75
# семантичний стан клітинки/події (ok | warn | err | dim | info) — колір береться з теми й оновлюється при її зміні
KIND_ROLE = Qt.ItemDataRole.UserRole + 7
DISK_WARN = 90


def fmt_uptime(sec):
    try:
        sec = int(sec)
    except Exception:
        return "—"
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return _TF('{0}д {1}г', d, h) if d else (_TF('{0}г {1}хв', h, m) if h else _TF('{0}хв', m))


def _pct(text):
    try:
        return int(str(text).strip().strip("%"))
    except Exception:
        return None


def tcp_ping(host, port, timeout=3.0):
    """Затримка TCP-з'єднання з портом SSH в мс, або None. Працює на всіх ОС (без ICMP/прав адміна)."""
    try:
        t0 = time.monotonic()
        sock = socket.create_connection((host, int(port)), timeout=timeout)
        ms = round((time.monotonic() - t0) * 1000)
        sock.close()
        return ms
    except Exception:
        return None


def probe_device(name, s, timeout=6.0, tcp_only=False, interval=60):
    """Опитує один пристрій. НІКОЛИ не кидає виняток назовні."""
    r = {"name": name, "host": s.get("host", ""), "status": "offline", "ping": None,
         "temp": None, "load": None, "disk": None, "mem": None, "uptime": None,
         "failed": None, "throttled": None, "clock": None, "volts": None, "extra": None,
         "profile": s, "ts": time.time(),
         "error": "", "time": time.strftime("%H:%M:%S"), "tcp_only": tcp_only}
    ssh = None
    try:
        host = (s.get("host") or "").strip()
        port = int(s.get("port", 22) or 22)
        if not host:
            r["status"] = _T("помилка профілю")
            return r
        jump = s.get("_jump")
        if s.get("jump") and not jump:
            r["status"] = _T("помилка профілю")
            r["error"] = _TF('Проміжний профіль «{0}» не знайдено', s.get('jump'))
            return r
        if jump:
            ping = tcp_ping(jump["host"], jump["port"], timeout)      # доступність пристрою за jump-хостом перевіряє повне опитування
        else:
            ping = tcp_ping(host, port, timeout)
        if ping is None:
            r["error"] = _T("TCP-з'єднання з портом SSH не вдалось")
            return r
        r["ping"] = ping
        if tcp_only:
            r["status"] = "online"
            return r

        target = {"host": host, "port": port, "username": s.get("username", ""), "auth_type": s.get("auth_type"),
                  "password": s.get("password", ""), "key_path": s.get("key_path", "")}
        try:
            t0 = time.monotonic()
            ssh = ssh_connect.connect(target, jump, timeout)
            if jump:
                r["ping"] = round((time.monotonic() - t0) * 1000)
        except paramiko.AuthenticationException:
            r["status"] = _T("помилка авторизації")
            return r
        except Exception as e:
            r["status"] = _T("ssh недоступний")
            r["error"] = str(e)
            return r

        stdin, stdout, stderr = ssh.exec_command(monitor_extra.build_cmd(STATS_CMD, s, interval), timeout=timeout)
        stdout.channel.settimeout(timeout)
        out = stdout.read().decode("utf-8", errors="replace")
        vals = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
        r["status"] = "online"
        try:
            if vals.get("T"):
                r["temp"] = round(int(vals["T"]) / 1000.0, 1)
            elif vals.get("T2"):
                r["temp"] = float(vals["T2"])
        except Exception:
            pass
        try:
            r["load"] = float(vals["L"]) if vals.get("L") else None
        except Exception:
            pass
        r["disk"] = _pct(vals.get("D"))
        r["mem"] = _pct(vals.get("M"))
        try:
            r["uptime"] = float(vals["U"]) if vals.get("U") else None
        except ValueError:
            r["uptime"] = None
        r["extra"] = monitor_extra.parse_extra(vals, s)
        try:
            r["failed"] = int(vals.get("F", "0") or 0)
        except Exception:
            r["failed"] = None
        r["throttled"] = power_status.parse_hex(vals["P"]) if vals.get("P") else None
        try:
            r["clock"] = round(int(vals["C"]) / 1e6) if vals.get("C") else None
        except Exception:
            pass
        try:
            r["volts"] = float(vals["V"]) if vals.get("V") else None
        except Exception:
            pass
    except Exception as e:
        r["error"] = str(e)
        if r["status"] == "online":
            r["status"] = _T("ssh недоступний")
    finally:
        try:
            if ssh:
                ssh.close()
        except Exception:
            pass
    return r


class _PollThread(QThread):
    """Паралельне повне опитування: результат кожного пристрою надсилається ОДРАЗУ, як тільки він готовий."""
    result = pyqtSignal(int, dict)
    done = pyqtSignal(int)

    def __init__(self, generation, profiles, tcp_only=(), workers=16, interval=60):
        super().__init__()
        self.interval = interval
        self.generation = generation
        self.profiles = profiles
        self.tcp_only = set(tcp_only)
        self.workers = workers
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        ex = ThreadPoolExecutor(max_workers=max(1, min(self.workers, len(self.profiles) or 1)))
        try:
            pending = {ex.submit(probe_device, n, s, 8.0, n in self.tcp_only, self.interval) for n, s in self.profiles}
            while pending and not self._stop:
                finished, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for f in finished:
                    try:
                        self.result.emit(self.generation, f.result())
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
            if not self._stop:
                self.done.emit(self.generation)


class _PresenceThread(QThread):
    """Дешева перевірка доступності (лише TCP) — без SSH-логінів, тож не спричиняє блокувань fail2ban."""
    result = pyqtSignal(int, str, object)
    done = pyqtSignal(int)

    def __init__(self, generation, profiles, workers=32):
        super().__init__()
        self.generation = generation
        self.profiles = profiles
        self.workers = workers
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        ex = ThreadPoolExecutor(max_workers=max(1, min(self.workers, len(self.profiles) or 1)))
        try:
            futs = {ex.submit(tcp_ping, (s.get("host") or "").strip(), int(s.get("port", 22) or 22), 3.0): n
                    for n, s in self.profiles}
            pending = set(futs)
            while pending and not self._stop:
                finished, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for f in finished:
                    try:
                        self.result.emit(self.generation, futs[f], f.result())
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
            if not self._stop:
                self.done.emit(self.generation)


class GroupStatusPanel(QWidget):
    open_profile = pyqtSignal(str)
    notify = pyqtSignal(str, str, str)       # заголовок, текст, вид (online/offline/alert)
    sample_added = pyqtSignal(str)
    status_changed = pyqtSignal(str, str)    # ім'я, online|offline|auth

    def __init__(self, sessions_file, default_groups, no_group_label, store=None, parent=None):
        super().__init__(parent)
        self.sessions_file = sessions_file
        self.default_groups = list(default_groups)
        self.no_group_label = no_group_label
        self.store = store
        self._gen = 0
        self._pgen = 0
        self._poll = None
        self._presence = None
        self._rows = {}
        self._names = []
        self._ok = 0
        self._total = 0
        self._dev = {}          # name -> {"state": None|"online"|"offline", "fails": int, "alerts": set()}
        self._auth_fail = set()
        self._rates = monitor_extra.RateTracker()
        self._watch = {}        # (пристрій, "service"/"container", назва) → останній стан

        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["lg"])
        lay.setSpacing(SPACE["md"])

        top = QHBoxLayout()
        top.setSpacing(SPACE["sm"])
        top.addWidget(set_font_px(StrongBodyLabel(_T("Стан групи пристроїв")), FONT_PX["subtitle"],
                                  QFont.Weight.DemiBold))
        top.addSpacing(SPACE["sm"])
        self.summary = set_secondary(CaptionLabel(""))
        top.addWidget(self.summary)
        top.addStretch()
        top.addWidget(set_secondary(BodyLabel(_T("Група:"))))
        self.group_combo = ComboBox()
        self.group_combo.setMinimumWidth(160)
        top.addWidget(self.group_combo)
        self.btn_refresh = PrimaryPushButton(FIF.SYNC, _T("Оновити зараз"))
        self.btn_refresh.clicked.connect(lambda: self.refresh())
        top.addWidget(self.btn_refresh)
        lay.addLayout(top)

        # фоновий моніторинг — окрема картка у два рядки (раніше один довгий рядок розпирав сторінку)
        mon_card = Card()
        mon = QHBoxLayout()
        mon.setSpacing(SPACE["sm"])
        self.chk_monitor = CheckBox(_T("Моніторинг у фоні"))
        self.chk_monitor.setToolTip(_T("Стежити за пристроями, навіть коли ця вкладка закрита, і надсилати сповіщення системи"))
        mon.addWidget(self.chk_monitor)
        mon.addSpacing(SPACE["md"])
        mon.addWidget(set_secondary(BodyLabel(_T("доступність кожні"))))
        self.presence_combo = ComboBox()
        self.presence_combo.addItems([o[0] for o in PRESENCE_OPTS])
        mon.addWidget(self.presence_combo)
        mon.addWidget(set_secondary(BodyLabel(_T("метрики кожні"))))
        self.metrics_combo = ComboBox()
        self.metrics_combo.addItems([o[0] for o in METRICS_OPTS])
        mon.addWidget(self.metrics_combo)
        mon.addStretch()
        mon_card.body.addLayout(mon)
        notify = QHBoxLayout()
        notify.setSpacing(SPACE["md"])
        notify.addWidget(set_secondary(BodyLabel(_T("Сповіщати, коли пристрій:"))))
        self.chk_online = CheckBox(_T("з'явився"))
        self.chk_offline = CheckBox(_T("зник"))
        self.chk_alerts = CheckBox(_T("тривоги"))
        self.chk_alerts.setToolTip(_T("тривоги (перегрів, диск, сервіс, живлення)"))
        for c in (self.chk_online, self.chk_offline, self.chk_alerts):
            notify.addWidget(c)
        notify.addStretch()
        self.btn_out = TransparentPushButton(FIF.SEND, _T("Назовні…"))
        self.btn_out.setToolTip(_T("Пересилати події моніторингу у webhook (Slack, Discord, ntfy…) або на пошту"))
        self.btn_out.clicked.connect(self._notify_settings)
        notify.addWidget(self.btn_out)
        mon_card.body.addLayout(notify)
        lay.addWidget(mon_card)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        for i, w in enumerate([160, 120, 170, 75, 70, 60, 70, 65, 80, 130, 160, 80]):
            self.table.setColumnWidth(i, w)
        self.table.cellDoubleClicked.connect(self._on_double)
        lay.addWidget(self.table, 3)

        lay.addWidget(SectionTitle(_T("Події")))
        self.event_list = QListWidget()
        self.event_list.setMaximumHeight(130)
        lay.addWidget(self.event_list, 1)

        hint = CaptionLabel(_T("Подвійний клік по рядку — відкрити пристрій у новій вкладці. Графіки й живлення — на вкладці «Метрики». "
                         "Опитування йде паралельно у фоні з таймаутами."))
        set_secondary(hint)
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self._presence_timer = QTimer(self)
        self._presence_timer.timeout.connect(self.presence_tick)
        self._metrics_timer = QTimer(self)
        self._metrics_timer.timeout.connect(lambda: self.refresh(auto=True))

        self._load_prefs()
        self.reload_groups()
        theme_changed(self)
        settings.changed.connect(self._recolor)
        self.chk_monitor.toggled.connect(self._on_monitor_toggled)
        self.presence_combo.currentIndexChanged.connect(self._on_prefs_changed)
        self.metrics_combo.currentIndexChanged.connect(self._on_prefs_changed)
        for c in (self.chk_online, self.chk_offline, self.chk_alerts):
            c.toggled.connect(self._on_prefs_changed)
        self.group_combo.currentIndexChanged.connect(self._on_group_changed)
        if self.chk_monitor.isChecked():
            QTimer.singleShot(1500, lambda: self._apply_monitor_state(initial=True))

    def _recolor(self):
        """Тема змінилась — перефарбувати клітинки й події за збереженим станом."""
        if not theme_changed(self):
            return
        items = [self.table.item(r, c) for r in range(self.table.rowCount()) for c in range(self.table.columnCount())]
        items += [self.event_list.item(i) for i in range(self.event_list.count())]
        for it in items:
            kind = it.data(KIND_ROLE) if it is not None else None
            if kind:
                it.setForeground(QColor(kind_color(kind)))

    def _notify_settings(self):
        from .notify_dialog import NotifyOutDialog
        NotifyOutDialog(self).exec()

    # ------------------------------------------------------------ prefs
    def _load_prefs(self):
        s = settings
        self.chk_monitor.setChecked(bool(s.get("monitor_enabled")))
        self.presence_combo.setCurrentIndex(max(0, min(len(PRESENCE_OPTS) - 1, int(s.get("monitor_presence")))))
        self.metrics_combo.setCurrentIndex(max(0, min(len(METRICS_OPTS) - 1, int(s.get("monitor_metrics")))))
        self.chk_online.setChecked(bool(s.get("notify_online")))
        self.chk_offline.setChecked(bool(s.get("notify_offline")))
        self.chk_alerts.setChecked(bool(s.get("notify_alerts")))

    def _on_prefs_changed(self, *_):
        settings.put(monitor_enabled=self.chk_monitor.isChecked(),
                     monitor_presence=self.presence_combo.currentIndex(),
                     monitor_metrics=self.metrics_combo.currentIndex(),
                     notify_online=self.chk_online.isChecked(), notify_offline=self.chk_offline.isChecked(),
                     notify_alerts=self.chk_alerts.isChecked())
        if self.chk_monitor.isChecked():
            self._apply_monitor_state()

    def _on_monitor_toggled(self, on):
        self._on_prefs_changed()
        self._apply_monitor_state(initial=on)

    def _apply_monitor_state(self, initial=False):
        if self.chk_monitor.isChecked():
            self._presence_timer.start(PRESENCE_OPTS[self.presence_combo.currentIndex()][1] * 1000)
            self._metrics_timer.start(METRICS_OPTS[self.metrics_combo.currentIndex()][1] * 1000)
            if initial:
                self.refresh(auto=True)
        else:
            self._presence_timer.stop()
            self._metrics_timer.stop()

    def _on_group_changed(self, *_):
        self._dev.clear()
        if self.chk_monitor.isChecked():
            self.refresh(auto=True)

    # -------------------------------------------------------------- data
    def _load_sessions(self):
        try:
            return profiles_io.load_profiles()
        except Exception:
            return {}

    def reload_groups(self):
        sessions = self._load_sessions()
        used = {(s.get("group") or "").strip() for s in sessions.values() if isinstance(s, dict)}
        groups = sorted((set(self.default_groups) | used) - {""}, key=str.lower)
        prev = self.group_combo.currentText() if self.group_combo.count() else ""
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItem(_T("Усі групи"))
        self.group_combo.addItems(groups)
        if any((s.get("group") or "").strip() == "" for s in sessions.values() if isinstance(s, dict)):
            self.group_combo.addItem(self.no_group_label)
        idx = self.group_combo.findText(prev)
        self.group_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.group_combo.blockSignals(False)

    def _selected_profiles(self):
        group = self.group_combo.currentText()
        out = []
        sessions = self._load_sessions()
        for name, s in sessions.items():
            if not isinstance(s, dict):
                continue
            g = (s.get("group") or "").strip()
            if group == _T("Усі групи") or (group == self.no_group_label and not g) or g == group:
                s = dict(s)
                if s.get("jump"):
                    s["_jump"] = profiles_io.resolve_jump(s, sessions)
                out.append((name, s))
        return sorted(out, key=lambda x: x[0].lower())

    def _sync_rows(self, profiles, placeholders):
        names = [n for n, _ in profiles]
        if names != self._names or placeholders:
            self._names = names
            self._rows = {n: i for i, n in enumerate(names)}
            self.table.setRowCount(len(names))
            for r, (name, s) in enumerate(profiles):
                self._set_row(r, {"name": name, "host": s.get("host", ""),
                                  "status": _T("опитування…") if placeholders else "—"})

    # ------------------------------------------------------------ polling
    def refresh(self, auto=False):
        try:
            if self._poll and self._poll.isRunning():
                return
            profiles = self._selected_profiles()
            if not auto:
                self._auth_fail.clear()
            self._gen += 1
            self._ok = 0
            self._total = len(profiles)
            self._sync_rows(profiles, placeholders=not auto)
            self.summary.setText(_TF('Опитування {0} пристроїв…', len(profiles)) if profiles else _T("У групі немає профілів"))
            if not profiles:
                return
            self.btn_refresh.setEnabled(False)
            tcp_only = {n for n, _ in profiles if auto and n in self._auth_fail}
            self._poll = _PollThread(self._gen, profiles, tcp_only,
                                     interval=METRICS_OPTS[self.metrics_combo.currentIndex()][1])
            self._poll.result.connect(self._on_result)
            self._poll.done.connect(self._on_done)
            self._poll.start()
        except Exception as e:
            self.summary.setText(_TF('Помилка оновлення: {0}', e))
            self.btn_refresh.setEnabled(True)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(300, self.collect_if_stale)

    def collect_if_stale(self):
        """Зібрати метрики, якщо останній вимір старший за інтервал метрик (вкладку відкрили — дані мають бути свіжі)."""
        try:
            interval = METRICS_OPTS[self.metrics_combo.currentIndex()][1]
            last = self.store.last_sample_ts() if self.store else 0
            if time.time() - last >= interval:
                self.refresh(auto=True)
        except Exception:
            pass

    def presence_tick(self):
        try:
            if self._presence and self._presence.isRunning():
                return
            profiles = [(n, s) for n, s in self._load_sessions().items()
                        if isinstance(s, dict) and not s.get("jump") and s.get("host")]
            if not profiles:
                return
            self._pgen += 1
            self._presence = _PresenceThread(self._pgen, profiles)
            self._presence.result.connect(self._on_presence)
            self._presence.start()
        except Exception:
            pass

    # ------------------------------------------------------------- results
    def _on_result(self, gen, r):
        try:
            if gen != self._gen:
                return
            name = r.get("name")
            row = self._rows.get(name)
            if row is None:
                return
            status = r.get("status", "")
            if status == _T("помилка авторизації"):
                self._auth_fail.add(name)
            online = status == "online"
            self.status_changed.emit(name, "online" if online else ("offline" if status == "offline" else "auth"))
            if online:
                self._ok += 1
            if r.get("tcp_only") and online:
                # легке опитування: оновлюємо лише пінг/час, метрики лишаємо попередні
                self._touch_row(row, r, auth_failed=name in self._auth_fail)
            else:
                self._set_row(row, r)
            self._track_presence(name, r.get("host", ""), r.get("ping") if status != "offline" else None)
            if online and not r.get("tcp_only"):
                self._check_alerts(name, r)
                self._store_sample(name, r)
            elif status == "offline" and self.store:
                try:
                    self.store.add(name, online=False)
                    self.sample_added.emit(name)
                except Exception:
                    pass
            self.summary.setText(_TF('Онлайн: {0} з {1}', self._ok, self._total))
        except Exception:
            pass

    def _store_sample(self, name, r):
        ex = r.get("extra") or {}
        ts = r.get("ts") or time.time()
        up = r.get("uptime")
        if self.store and name not in self._rates.prev:
            try:
                last = self.store.latest(name, "uptime")
                if last:
                    self._rates.seed(name, last[0], last[1])
            except Exception:
                pass
        rates, reboot = self._rates.update(name, ts, up, ex.get("net"), ex.get("io"))
        if reboot is not None:
            when = time.strftime("%d.%m %H:%M", time.localtime(reboot))
            self._emit_event(name, "reboot", _TF("🔄 {0} перезавантажився ({1})", name, when),
                             popup=self.chk_alerts.isChecked(), title=_T("Перезавантаження"), ts=reboot)
        if not self.store:
            return
        try:
            self.store.add(name, online=True, ts=ts, ping=r.get("ping"), temp=r.get("temp"), load=r.get("load"),
                           mem=r.get("mem"), disk=r.get("disk"), throttled=r.get("throttled"),
                           failed=r.get("failed"), clock=r.get("clock"), volts=r.get("volts"), uptime=up,
                           jerr=ex.get("jerr"), custom=monitor_extra.custom_json(ex.get("custom")), **rates)
            self.sample_added.emit(name)
        except Exception:
            pass

    def _on_done(self, gen):
        try:
            if gen == self._gen:
                self.btn_refresh.setEnabled(True)
                self.summary.setText(_TF('Онлайн: {0} з {1}  •  оновлено {2}', self._ok, self._total, time.strftime('%H:%M:%S')))
        except Exception:
            pass

    def _on_presence(self, gen, name, ms):
        try:
            if gen != self._pgen:
                return
            row = self._rows.get(name)
            host = ""
            sess = self._load_sessions().get(name, {})
            if isinstance(sess, dict):
                host = sess.get("host", "")
            if name not in self._auth_fail:
                self.status_changed.emit(name, "online" if ms is not None else "offline")
            if self.chk_monitor.isChecked():
                self._track_presence(name, host, ms)
                if self.store:
                    try:
                        if self.store.add_presence(name, ms):
                            self.sample_added.emit(name)
                    except Exception:
                        pass
            if row is not None:
                st = self.table.item(row, 2)
                if ms is None:
                    self._cell(row, 2, "○ offline", "err")
                    self._cell(row, 3, "—", None)
                else:
                    if st is not None and ("offline" in st.text() or st.text().strip() in ("—", "— —")):
                        self._cell(row, 2, "● online", "ok")
                    pcol = "ok" if ms < 100 else "warn" if ms < 400 else "err"
                    self._cell(row, 3, f"{ms} ms", pcol)
                self._cell(row, 11, time.strftime("%H:%M:%S"))
        except Exception:
            pass

    # ------------------------------------------------- events / notifications
    def _emit_event(self, name, kind, text, popup=True, title=None, ts=None):
        stamp = time.strftime("%H:%M:%S")
        it = QListWidgetItem(f"[{stamp}]  {text}")
        col = {"online": "ok", "offline": "err", "alert": "warn", "reboot": "info"}.get(kind)
        if col:
            it.setData(KIND_ROLE, col)
            it.setForeground(QColor(kind_color(col)))
        self.event_list.insertItem(0, it)
        while self.event_list.count() > 200:
            self.event_list.takeItem(self.event_list.count() - 1)
        if self.store:
            try:
                self.store.add_event(name, kind, text, ts)
            except Exception:
                pass
        if popup:
            self.notify.emit(title or name, text, kind)
        try:
            from . import notify_out
            notify_out.dispatch(name, kind, title or name, text)
        except Exception:
            pass

    def _track_presence(self, name, host, ms):
        st = self._dev.setdefault(name, {"state": None, "fails": 0, "alerts": set()})
        if ms is not None:
            st["fails"] = 0
            if st["state"] != "online":
                prev = st["state"]
                st["state"] = "online"
                if prev == "offline":
                    self._emit_event(name, "online", _TF("🟢 {0} з'явився в мережі ({1})", name, host),
                                     popup=self.chk_online.isChecked(), title=_T("Пристрій з'явився"))
        else:
            st["fails"] += 1
            if st["state"] is None:
                st["state"] = "offline"          # початковий стан, без сповіщення
            elif st["state"] == "online" and st["fails"] >= 2:
                st["state"] = "offline"
                st["alerts"].clear()
                self._emit_event(name, "offline", _TF('🔴 {0} зник з мережі ({1})', name, host),
                                 popup=self.chk_offline.isChecked(), title=_T("Пристрій зник"))

    def _check_alerts(self, name, r):
        st = self._dev.setdefault(name, {"state": "online", "fails": 0, "alerts": set()})
        thr = r.get("throttled")
        prof = r.get("profile") or {}
        th = monitor_extra.thresholds_for(prof)
        t_lim = th["temp"][1] or TEMP_WARN
        d_lim = th["disk"][1] or DISK_WARN
        m_lim = th["mem"][1]
        conds = {
            "temp": (r.get("temp") is not None and r["temp"] >= t_lim,
                     _TF('🌡️ {0}: температура {1} °C (≥ {2})', name, r.get('temp'), f"{t_lim:g}"), _T("Перегрів")),
            "disk": (r.get("disk") is not None and r["disk"] >= d_lim,
                     _TF('💾 {0}: диск заповнений на {1}%', name, r.get('disk')), _T("Диск майже заповнений")),
            "mem": (m_lim is not None and r.get("mem") is not None and r["mem"] >= m_lim,
                    _TF("🧠 {0}: пам'ять зайнята на {1}%", name, r.get("mem")), _T("Бракує пам'яті")),
            "failed": (bool(r.get("failed")), _TF('❌ {0}: збійних сервісів — {1}', name, r.get('failed')), _T("Впав сервіс")),
            "undervolt": (thr is not None and bool(thr & 1),
                          _TF('⚡ {0}: недостатня напруга живлення! Перевірте блок живлення', name), _T("Недостатня напруга")),
            "throttle": (thr is not None and bool(thr & 0b1110) and not (thr & 1),
                         _TF('🔥 {0}: процесор знижує частоту (тротлінг)', name), _T("Тротлінг")),
        }
        ex = r.get("extra") or {}
        conds.update(monitor_extra.custom_alerts(name, prof, ex.get("custom") or {}))
        for kind, states, ok in (("service", ex.get("services") or {}, monitor_extra.SERVICE_OK),
                                 ("container", ex.get("containers") or {}, monitor_extra.CONTAINER_OK)):
            for unit, state in states.items():
                key = (name, kind, unit)
                prev = self._watch.get(key)
                self._watch[key] = state
                if prev is None or (prev in ok) == (state in ok):
                    if prev is None and state not in ok:
                        self._emit_event(name, "alert", monitor_extra.watch_text(name, kind, unit, state),
                                         popup=self.chk_alerts.isChecked(), title=_T("Сервіс не працює"))
                    continue
                if state in ok:
                    self._emit_event(name, "online", monitor_extra.watch_text(name, kind, unit, state),
                                     popup=self.chk_alerts.isChecked(), title=_T("Сервіс відновився"))
                else:
                    self._emit_event(name, "alert", monitor_extra.watch_text(name, kind, unit, state),
                                     popup=self.chk_alerts.isChecked(), title=_T("Сервіс не працює"))
        for key, (active, text, title) in conds.items():
            if active and key not in st["alerts"]:
                st["alerts"].add(key)
                self._emit_event(name, "alert", text, popup=self.chk_alerts.isChecked(), title=title)
            elif not active and key in st["alerts"]:
                st["alerts"].discard(key)

    # --------------------------------------------------------------- table
    def _cell(self, row, col, text, color=None):
        it = self.table.item(row, col)
        if it is None:
            it = QTableWidgetItem()
            self.table.setItem(row, col, it)
        it.setText(text)
        it.setData(KIND_ROLE, color)
        if color:
            it.setForeground(QColor(kind_color(color)))
        else:
            it.setData(Qt.ItemDataRole.ForegroundRole, None)

    def _touch_row(self, row, r, auth_failed=False):
        ping = r.get("ping")
        if auth_failed:
            self._cell(row, 2, _T("○ помилка авторизації"), "err")
        else:
            self._cell(row, 2, "● online", "ok")
        pcol = None if ping is None else ("ok" if ping < 100 else "warn" if ping < 400 else "err")
        self._cell(row, 3, "—" if ping is None else f"{ping} ms", pcol)
        self._cell(row, 11, r.get("time", ""))

    def _set_row(self, row, r):
        status = r.get("status", "")
        scolor = {"online": "ok", _T("опитування…"): "dim", "—": "dim"}.get(status, "err")
        self._cell(row, 0, r.get("name", ""))
        self._cell(row, 1, r.get("host", ""))
        self._cell(row, 2, ("● " if status == "online" else "○ ") + status, scolor)
        ping = r.get("ping")
        pcol = None if ping is None else ("ok" if ping < 100 else "warn" if ping < 400 else "err")
        self._cell(row, 3, "—" if ping is None else f"{ping} ms", pcol)
        t = r.get("temp")
        self._cell(row, 4, "—" if t is None else f"{t}",
                   None if t is None else ("err" if t >= TEMP_WARN else "warn" if t >= 65 else "ok"))
        ld = r.get("load")
        self._cell(row, 5, "—" if ld is None else f"{ld:.2f}")
        d = r.get("disk")
        self._cell(row, 6, "—" if d is None else f"{d}%",
                   None if d is None else ("err" if d >= DISK_WARN else "warn" if d >= 80 else None))
        m = r.get("mem")
        self._cell(row, 7, "—" if m is None else f"{m}%",
                   None if m is None else ("err" if m >= 90 else "warn" if m >= 80 else None))
        self._cell(row, 8, fmt_uptime(r["uptime"]) if r.get("uptime") is not None else "—")
        f = r.get("failed")
        self._cell(row, 9, "—" if f is None else str(f), "warn" if f else None)
        ptxt, pcol2 = power_status.short(r.get("throttled"))
        self._cell(row, 10, plain(ptxt), pcol2)
        self._cell(row, 11, r.get("time", ""))
        if r.get("error"):
            self.table.item(row, 2).setToolTip(r["error"])

    def _on_double(self, row, col):
        it = self.table.item(row, 0)
        if it:
            self.open_profile.emit(it.text())

    def shutdown(self):
        self._presence_timer.stop()
        self._metrics_timer.stop()
        for t in (self._poll, self._presence):
            if t:
                try:
                    t.stop()
                    t.wait(2000)
                except Exception:
                    pass
