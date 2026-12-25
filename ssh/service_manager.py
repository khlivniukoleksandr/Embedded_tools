"""Менеджер сервісів systemd: список unit-ів, дії Start/Stop/Restart/Enable/Disable,
редагування unit-файлу, daemon-reload та живі логи `journalctl -f` з підсвіткою помилок.
"""
from core.i18n import _T, _TF
import re
import base64
import shlex
import socket
import time
from collections import deque

import paramiko
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QSplitter, QTabWidget, QPlainTextEdit, QMessageBox, QMenu, QFileDialog, QFrame
)
from qfluentwidgets import (
    LineEdit, ComboBox, PushButton, PrimaryPushButton, BodyLabel, CaptionLabel, CheckBox, SearchLineEdit,
    StrongBodyLabel, TransparentToggleToolButton, TransparentToolButton, VerticalSeparator
)
from qfluentwidgets import FluentIcon as FIF

from . import ansi_console
from core.app_settings import settings
from core.theme import FONT_PX, RADIUS, SPACE, tok
from core.ui import StatusBadge, kind_color, set_font_px, set_secondary, theme_changed
from .menu_icons import menu_action, plain
from .netctl.models import scrub
from .netctl.runner import build_payload, sudo_wrap
from .system_logs import open_stream_channel, stream_secrets
from .threads import is_connection_error

CRITICAL_UNITS = {
    "ssh.service", "sshd.service", "networking.service", "networkmanager.service",
    "systemd-networkd.service", "dhcpcd.service", "wpa_supplicant.service", "systemd-logind.service",
}

ERROR_RE = re.compile(r"\b(error|err|fail(ed|ure)?|fatal|critical|crit|panic|traceback|exception|segfault|"
                      r"denied|refused|timeout|timed out|killed|core dumped|oom)\b", re.I)
WARN_RE = re.compile(r"\b(warn(ing)?|deprecated|retry(ing)?|unable|cannot|can't|could not|not found)\b", re.I)
OK_RE = re.compile(r"\b(started|starting|active \(running\)|success(fully)?|listening|ready|reached target)\b", re.I)
STOP_RE = re.compile(r"\b(stopping|stopped|deactivated|exited|terminated|shutting down)\b", re.I)
TS_RE = re.compile(r"^\d{4}-\d\d-\d\d[T ][\d:.+\-]+")
PROC_RE = re.compile(r"\S+\[\d+\]:")


def is_problem(line):
    return bool(ERROR_RE.search(line) or WARN_RE.search(line))


# --------------------------------------------------------------------------- threads
class CmdThread(QThread):
    done = pyqtSignal(int, str, str)       # code, output, tag
    problem = pyqtSignal(str)

    def __init__(self, ssh_client, cmd, tag="", sudo_password=None, timeout=60):
        super().__init__()
        self.ssh_client = ssh_client
        self.cmd = cmd
        self.tag = tag
        self.sudo_password = sudo_password
        self.timeout = timeout

    def run(self):
        try:
            use_sudo = self.sudo_password is not None
            # пароль sudo — лише у stdin (контракт netctl.runner), не в argv: інакше його видно в `ps` на платі;
            # `exec </dev/null` — щоб непрочитаний пароль (NOPASSWD) не став stdin самої команди
            full = sudo_wrap("exec </dev/null\n" + self.cmd) if use_sudo else self.cmd
            stdin, stdout, stderr = self.ssh_client.exec_command(full, timeout=self.timeout)
            if use_sudo:
                try:                    # швидка команда може завершитись до запису stdin
                    stdin.write(build_payload(self.sudo_password, True, None))
                    stdin.flush()
                    stdin.channel.shutdown_write()
                except OSError:
                    pass
            stdout.channel.settimeout(self.timeout)
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            code = stdout.channel.recv_exit_status()
            text = scrub((out + err).replace("\r\n", "\n"), stream_secrets(self.sudo_password, use_sudo))
            self.done.emit(code, text, self.tag)
        except Exception as e:
            if is_connection_error(e):
                self.problem.emit(str(e))
            self.done.emit(-1, str(e), self.tag)


class JournalThread(QThread):
    chunk = pyqtSignal(str)
    ended = pyqtSignal(str)

    def __init__(self, ssh_client, unit, lines=200, sudo_password=None):
        super().__init__()
        self.ssh_client = ssh_client
        self.unit = unit
        self.lines = lines
        self.sudo_password = sudo_password
        self._stop = False
        self.channel = None

    def stop(self):
        self._stop = True
        try:
            if self.channel and not self.channel.closed:
                try:
                    self.channel.shutdown_write()   # EOF у stdin — stream_script зупиняє віддалений journalctl
                except Exception:
                    pass
                self.channel.close()
        except Exception:
            pass

    def run(self):
        reason = ""
        try:
            use_sudo = self.sudo_password is not None
            secrets = stream_secrets(self.sudo_password, use_sudo)
            base = f"journalctl -u {shlex.quote(self.unit)} -n {int(self.lines)} -f --no-pager -o short-iso"
            # без pty: пароль sudo йде лише у stdin каналу (раніше — `printf <пароль> | sudo`, видно в `ps`)
            self.channel = open_stream_channel(self.ssh_client, base, use_sudo, self.sudo_password)
            buf = b""
            while not self._stop:
                try:
                    data = self.channel.recv(16384)
                    if not data:
                        break
                    buf += data
                    if b"\n" in buf:
                        done, buf = buf.rsplit(b"\n", 1)
                        self.chunk.emit(self._text(done, secrets))
                except socket.timeout:
                    if self.channel.exit_status_ready() and not self.channel.recv_ready():
                        break
                    continue
            if buf and not self._stop:
                self.chunk.emit(self._text(buf, secrets))
            if not self._stop:
                reason = _T("Потік журналу завершився.")
        except Exception as e:
            if not self._stop:
                reason = _TF('Потік журналу перервано: {0}', e)
        finally:
            try:
                if self.channel and not self.channel.closed:
                    self.channel.close()
            except Exception:
                pass
        if not self._stop:
            self.ended.emit(reason)

    @staticmethod
    def _text(data, secrets):
        text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "")
        return scrub(text, secrets)


# ------------------------------------------------------------------------ highlighting
class LogHighlighter(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.refresh_colors()

    def refresh_colors(self):
        pal = ansi_console.palette_for(settings.get("console_bg"))
        self.c_err = QColor(pal[91] if QColor(settings.get("console_bg")).lightness() < 140 else pal[31])
        self.c_warn = QColor(pal[93] if QColor(settings.get("console_bg")).lightness() < 140 else pal[33])
        self.c_ok = QColor(pal[92] if QColor(settings.get("console_bg")).lightness() < 140 else pal[32])
        self.c_stop = QColor("#fb923c")
        self.c_dim = QColor(pal[90])
        self.c_proc = QColor(pal[96] if QColor(settings.get("console_bg")).lightness() < 140 else pal[36])

    @staticmethod
    def _fmt(color, bold=False):
        f = QTextCharFormat()
        f.setForeground(color)
        if bold:
            f.setFontWeight(QFont.Weight.Bold)
        return f

    def highlightBlock(self, text):
        m = TS_RE.match(text)
        if m:
            self.setFormat(m.start(), m.end() - m.start(), self._fmt(self.c_dim))
        for pm in PROC_RE.finditer(text):
            self.setFormat(pm.start(), pm.end() - pm.start(), self._fmt(self.c_proc))
        if ERROR_RE.search(text):
            start = m.end() if m else 0
            self.setFormat(start, len(text) - start, self._fmt(self.c_err, True))
        elif WARN_RE.search(text):
            start = m.end() if m else 0
            self.setFormat(start, len(text) - start, self._fmt(self.c_warn))
        elif STOP_RE.search(text):
            for sm in STOP_RE.finditer(text):
                self.setFormat(sm.start(), sm.end() - sm.start(), self._fmt(self.c_stop, True))
        elif OK_RE.search(text):
            for sm in OK_RE.finditer(text):
                self.setFormat(sm.start(), sm.end() - sm.start(), self._fmt(self.c_ok, True))


class StatusHighlighter(QSyntaxHighlighter):
    def highlightBlock(self, text):
        light = QColor(settings.get("console_bg")).lightness() > 140
        green, red, yellow = ("#2d7a00", "#c00000", "#8a6d00") if light else ("#8ae234", "#ef2929", "#fce94f")
        for pat, col in ((r"active \(running\)", green), (r"active \(exited\)", green), (r"failed", red),
                         (r"inactive \(dead\)", "#888888"), (r"activating", yellow), (r"\benabled\b", green),
                         (r"\bdisabled\b", "#888888"), (r"●", green)):
            for m in re.finditer(pat, text):
                f = QTextCharFormat()
                f.setForeground(QColor(col))
                f.setFontWeight(QFont.Weight.Bold)
                self.setFormat(m.start(), m.end() - m.start(), f)
        if ERROR_RE.search(text):
            f = QTextCharFormat()
            f.setForeground(QColor(red))
            self.setFormat(0, len(text), f)


# ----------------------------------------------------------------------------- panel
class ServiceManagerPanel(QWidget):
    failed_count = pyqtSignal(int)

    COLS = [_T("Сервіс"), _T("Стан"), _T("Підстан"), _T("Автозапуск"), _T("Опис")]

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.units = {}               # показані сервіси: name -> dict
        self.all_units = {}
        self.user_names = set()
        self._list_thread = None
        self._cmd_threads = []
        self._journal = None
        self._busy = False
        self._selected = None
        self._lines = deque(maxlen=5000)
        self._paused = False
        self._pending = []
        self._live_desired = True
        self._sid = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACE["sm"], 0, 0)
        root.setSpacing(SPACE["sm"])

        # ---------- верхня панель
        top = QHBoxLayout()
        top.setSpacing(SPACE["sm"])
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(plain(_T("🔎 Пошук сервісу за назвою чи описом…")))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        top.addWidget(self.search, 3)
        self.state_filter = ComboBox()
        self.state_filter.addItems([_T("Усі"), _T("Працюють"), _T("Збійні"), _T("Неактивні"), _T("З автозапуском")])
        self.state_filter.currentIndexChanged.connect(self._apply_filter)
        top.addWidget(self.state_filter, 1)
        self.chk_auto = CheckBox(_T("Автооновлення"))
        self.chk_auto.setChecked(True)
        top.addWidget(self.chk_auto)
        self.chk_system = CheckBox(_T("Показати системні"))
        self.chk_system.setToolTip(_T("За замовчуванням показуються лише створені вами сервіси (/etc/systemd/system)"))
        self.chk_system.toggled.connect(self._rebuild_view)
        top.addWidget(self.chk_system)
        self.btn_refresh = PushButton(FIF.SYNC, plain(_T("🔄 Оновити")))
        self.btn_refresh.clicked.connect(self.refresh)
        top.addWidget(self.btn_refresh)
        root.addLayout(top)
        self.summary = set_secondary(CaptionLabel(""))
        root.addWidget(self.summary)

        # ---------- таблиця + низ
        split = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(split, 1)

        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(True)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        for i, w in enumerate([260, 100, 100, 110]):
            self.table.setColumnWidth(i, w)
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        split.addWidget(self.table)

        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, SPACE["sm"], 0, 0)
        bl.setSpacing(SPACE["sm"])

        # ---------- кнопки дій
        act = QHBoxLayout()
        act.setSpacing(SPACE["xs"])
        self.sel_label = set_font_px(StrongBodyLabel(_T("Оберіть сервіс")), FONT_PX["subtitle"])
        self.sel_label.setMinimumWidth(80)
        act.addWidget(self.sel_label, 1)
        self.btn_start = PrimaryPushButton(FIF.PLAY, "Start")
        self.btn_stop = PushButton(FIF.PAUSE, "Stop")
        self.btn_restart = PushButton(FIF.SYNC, "Restart")

        def tool(icon, tip):
            b = TransparentToolButton(icon)
            b.setToolTip(tip)
            return b
        self.btn_enable = tool(FIF.ACCEPT, _T("Enable — запускати сервіс під час завантаження"))
        self.btn_disable = tool(FIF.CANCEL, _T("Disable — не запускати під час завантаження"))
        self.btn_edit = tool(FIF.EDIT, plain(_T("📝 Unit-файл")))
        self.btn_more = tool(FIF.MORE, _T("Інші дії: reload, reset-failed, mask / unmask…"))
        self.btn_reload = tool(FIF.UPDATE, "systemctl daemon-reload")
        self.btn_new = PushButton(FIF.ADD, plain(_T("➕ Новий сервіс")))
        self.btn_wizard = tool(FIF.ROBOT, plain(_T("🧙 Редагувати в майстрі")))
        self.action_buttons = [self.btn_start, self.btn_stop, self.btn_restart, self.btn_enable,
                               self.btn_disable, self.btn_edit, self.btn_wizard, self.btn_more]
        self.btn_start.clicked.connect(lambda: self.do_action("start"))
        self.btn_stop.clicked.connect(lambda: self.do_action("stop"))
        self.btn_restart.clicked.connect(lambda: self.do_action("restart"))
        self.btn_enable.clicked.connect(lambda: self.do_action("enable"))
        self.btn_disable.clicked.connect(lambda: self.do_action("disable"))
        self.btn_edit.clicked.connect(self.edit_unit_file)
        self.btn_reload.clicked.connect(self.daemon_reload)
        self.btn_new.clicked.connect(self.create_service)
        self.btn_wizard.clicked.connect(self.edit_in_wizard)
        self.btn_more.clicked.connect(self._more_menu)
        groups = ((self.btn_start, self.btn_stop, self.btn_restart), (self.btn_enable, self.btn_disable),
                  (self.btn_edit, self.btn_wizard, self.btn_more), (self.btn_reload, self.btn_new))
        for i, group in enumerate(groups):
            if i:
                line = VerticalSeparator()
                line.setFixedHeight(20)
                act.addWidget(line, 0, Qt.AlignmentFlag.AlignVCenter)
            for b in group:
                act.addWidget(b)
        bl.addLayout(act)

        # ---------- вкладки: логи / статус / unit-файл
        self.detail_tabs = QTabWidget()
        self.detail_tabs.setDocumentMode(True)
        self.detail_tabs.currentChanged.connect(self._on_detail_tab)
        bl.addWidget(self.detail_tabs, 1)

        logs = QWidget()
        ll = QVBoxLayout(logs)
        ll.setContentsMargins(0, SPACE["sm"], 0, 0)
        ll.setSpacing(SPACE["sm"])
        lt = QHBoxLayout()
        lt.setSpacing(SPACE["sm"])
        self.live_label = StatusBadge(plain(_T("○ зупинено")), "neutral")
        lt.addWidget(self.live_label)
        lt.addWidget(set_secondary(BodyLabel(_T("Рядків:"))))
        self.lines_combo = ComboBox()
        self.lines_combo.addItems(["100", "200", "500", "1000"])
        self.lines_combo.setCurrentIndex(1)
        self.lines_combo.currentIndexChanged.connect(lambda: self.restart_stream())
        lt.addWidget(self.lines_combo)
        self.log_filter = LineEdit()
        self.log_filter.setPlaceholderText(_T("Фільтр логів…"))
        self.log_filter.setClearButtonEnabled(True)
        self.log_filter.textChanged.connect(self._rebuild_log)
        lt.addWidget(self.log_filter, 1)
        # перемикачі-іконки замість широких чекбоксів: рядок логів вміщається у 1366 px
        self.chk_problems = TransparentToggleToolButton(FIF.FILTER)
        self.chk_problems.setToolTip(_T("Лише помилки/попередження"))
        self.chk_problems.toggled.connect(self._rebuild_log)
        lt.addWidget(self.chk_problems)
        self.chk_scroll = TransparentToggleToolButton(FIF.DOWN)
        self.chk_scroll.setToolTip(_T("Автопрокрутка"))
        self.chk_scroll.setChecked(True)
        lt.addWidget(self.chk_scroll)
        self.btn_expand = TransparentToolButton(FIF.FULL_SCREEN)
        self.btn_expand.setToolTip(_T("Розгорнути логи (сховати список сервісів)"))
        self.btn_expand.setCheckable(True)
        self.btn_expand.toggled.connect(lambda on: self.table.setVisible(not on))
        lt.addWidget(self.btn_expand)
        self.btn_pause = TransparentToolButton(FIF.PAUSE)
        self.btn_pause.setToolTip(plain(_T("⏸ Пауза")))
        self.btn_pause.clicked.connect(self._toggle_pause)
        lt.addWidget(self.btn_pause)
        btn_clear = TransparentToolButton(FIF.BROOM)
        btn_clear.setToolTip(_T("Очистити вікно логів"))
        btn_clear.clicked.connect(self._clear_logs)
        lt.addWidget(btn_clear)
        btn_save = TransparentToolButton(FIF.SAVE)
        btn_save.setToolTip(_T("Зберегти лог у файл"))
        btn_save.clicked.connect(self._save_logs)
        lt.addWidget(btn_save)
        ll.addLayout(lt)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log_hl = LogHighlighter(self.log_view.document())
        ll.addWidget(self.log_view, 1)
        self.log_stats = set_secondary(CaptionLabel(""))
        ll.addWidget(self.log_stats)
        self.detail_tabs.addTab(logs, plain(_T("📜 Живі логи")))

        self.status_view = QPlainTextEdit()
        self.status_view.setReadOnly(True)
        self.status_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.status_hl = StatusHighlighter(self.status_view.document())
        self.detail_tabs.addTab(self.status_view, plain(_T("ℹ️ Статус")))

        self.unit_view = QPlainTextEdit()
        self.unit_view.setReadOnly(True)
        self.unit_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.detail_tabs.addTab(self.unit_view, plain(_T("📄 Unit-файл")))

        split.addWidget(bottom)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([150, 700])
        split.setChildrenCollapsible(False)
        self.table.setMinimumHeight(90)

        self._select_timer = QTimer(self)
        self._select_timer.setSingleShot(True)
        self._select_timer.setInterval(300)
        self._select_timer.timeout.connect(self._after_selection)

        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(10_000)
        self._auto_timer.timeout.connect(self._auto_tick)
        self._auto_timer.start()

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(120)
        self._flush_timer.timeout.connect(self._flush_pending)
        self._flush_timer.start()

        settings.changed.connect(self.apply_style)
        self.apply_style()
        self._update_buttons()

    # ------------------------------------------------------------- style
    def apply_style(self):
        bg, fg = settings.get("console_bg"), settings.get("console_fg")
        fam = settings.get("console_font")
        size = max(8, int(settings.get("console_font_size") * 0.8))
        css = (f"QPlainTextEdit {{ background:{bg}; color:{fg}; border:1px solid {tok()['border']};"
               f" border-radius:{RADIUS['md']}px; padding:6px; font-family:'{fam}','Ubuntu Mono','DejaVu Sans Mono',monospace;"
               f" font-size:{size}px; }}")
        for v in (self.log_view, self.status_view, self.unit_view):
            v.setStyleSheet(css)
        self.log_hl.refresh_colors()
        self.log_hl.rehighlight()
        self.status_hl.rehighlight()
        if theme_changed(self):
            for i, icon in enumerate((FIF.HISTORY, FIF.INFO, FIF.DOCUMENT)):
                self.detail_tabs.setTabIcon(i, icon.icon())
            if self.units:
                self._fill_table()          # кольори станів у таблиці беруться з теми

    # ------------------------------------------------------- connection hooks
    @property
    def ssh(self):
        return self.host.ssh_client

    def _connected(self):
        return bool(self.ssh) and not getattr(self.host, "_connection_loss_handled", False)

    def on_connected(self):
        self.refresh()

    def on_disconnected(self):
        self.stop_stream()
        self.units.clear()
        self.all_units.clear()
        self.user_names.clear()
        self.table.setRowCount(0)
        self.summary.setText("")
        self.sel_label.setText(_T("Оберіть сервіс"))
        self._selected = None
        self.failed_count.emit(0)
        self._update_buttons()

    def on_reconnected(self):
        self.refresh()
        self.restart_stream()

    def shutdown(self):
        self._auto_timer.stop()
        self._flush_timer.stop()
        self.stop_stream()
        for t in list(self._cmd_threads) + ([self._list_thread] if self._list_thread else []):
            try:
                t.wait(1500)
            except Exception:
                pass

    def showEvent(self, e):
        super().showEvent(e)
        if self._connected() and self._selected and self._live_desired:
            self.restart_stream()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.stop_stream()

    # ------------------------------------------------------------ unit list
    def _auto_tick(self):
        if self.chk_auto.isChecked() and self.isVisible() and self._connected() and not self._busy:
            self.refresh(silent=True)

    def refresh(self, silent=False):
        if not self._connected():
            return
        if self._list_thread and self._list_thread.isRunning():
            return
        cmd = ("systemctl list-units --type=service --all --no-legend --no-pager --plain 2>&1; "
               "echo '###FILES###'; "
               "systemctl list-unit-files --type=service --no-legend --no-pager --plain 2>&1; "
               "echo '###USER###'; "
               "find /etc/systemd/system /usr/local/lib/systemd/system -maxdepth 1 -type f -name '*.service' "
               "-printf '%f\\n' 2>/dev/null")
        t = CmdThread(self.ssh, cmd, tag="list", timeout=30)
        t.done.connect(self._on_list_done)
        t.problem.connect(lambda m: self.host.handle_connection_loss(m))
        self._list_thread = t
        if not silent:
            self.btn_refresh.setEnabled(False)
            self.summary.setText(_T("Оновлення…"))
        t.start()

    def _on_list_done(self, code, out, tag):
        self.btn_refresh.setEnabled(True)
        try:
            if code != 0 and not out.strip():
                self.summary.setText(_T("Не вдалося отримати список сервісів"))
                return
            units_part, _, rest = out.partition("###FILES###")
            files_part, _, user_part = rest.partition("###USER###")
            self.user_names = {l.strip() for l in user_part.splitlines() if l.strip().endswith(".service")}
            units = {}
            for line in units_part.splitlines():
                line = line.strip().lstrip("●").strip()
                if not line or not line.split()[0].endswith(".service"):
                    continue
                p = line.split(None, 4)
                if len(p) < 4:
                    continue
                units[p[0]] = {"name": p[0], "load": p[1], "active": p[2], "sub": p[3],
                               "desc": p[4] if len(p) > 4 else "", "enabled": ""}
            for line in files_part.splitlines():
                p = line.split()
                if len(p) >= 2 and p[0].endswith(".service"):
                    u = units.setdefault(p[0], {"name": p[0], "load": "not-loaded", "active": "inactive",
                                                 "sub": "dead", "desc": "", "enabled": ""})
                    u["enabled"] = p[1]
            self.all_units = units
            self._rebuild_view()
        except Exception as e:
            self.summary.setText(_TF('Помилка розбору: {0}', e))

    def _rebuild_view(self):
        """Показуємо лише власноруч створені сервіси (unit-файли в /etc/systemd/system),
        якщо не ввімкнено "системні"."""
        if self.chk_system.isChecked():
            self.units = dict(self.all_units)
        else:
            self.units = {n: u for n, u in self.all_units.items() if n in self.user_names}
        self._fill_table()

    def _fill_table(self):
        sel = self._selected
        self.table.blockSignals(True)          # перебудова таблиці НЕ повинна скидати вибір і зупиняти логи
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for name in sorted(self.units, key=str.lower):
            u = self.units[name]
            r = self.table.rowCount()
            self.table.insertRow(r)
            vals = [name, u["active"], u["sub"], u["enabled"] or "—", u["desc"]]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 1:
                    it.setForeground(QColor(kind_color({"active": "ok", "failed": "err", "activating": "warn",
                                                        "reloading": "warn"}.get(v, "dim"))))
                    f = it.font()
                    f.setBold(v in ("active", "failed"))
                    it.setFont(f)
                elif c == 3:
                    it.setForeground(QColor(kind_color({"enabled": "ok", "masked": "err",
                                                        "enabled-runtime": "ok"}.get(v, "dim"))))
                self.table.setItem(r, c, it)
        self.table.setSortingEnabled(True)
        self._apply_filter()
        failed = sum(1 for u in self.units.values() if u["active"] == "failed")
        self.failed_count.emit(failed)
        if sel:
            if sel in self.units:
                self._select_by_name(sel)
            else:                                # сервіс зник зі списку
                self._selected = None
                self.sel_label.setText(_T("Оберіть сервіс"))
                self.stop_stream()
                self._update_buttons()
        self.table.blockSignals(False)

    def _apply_filter(self, *_):
        q = self.search.text().strip().lower()
        mode = self.state_filter.currentIndex()
        shown = 0
        for r in range(self.table.rowCount()):
            name = self.table.item(r, 0).text()
            u = self.units.get(name, {})
            ok = True
            if q and q not in name.lower() and q not in u.get("desc", "").lower():
                ok = False
            if ok and mode == 1:
                ok = u.get("active") == "active"
            elif ok and mode == 2:
                ok = u.get("active") == "failed"
            elif ok and mode == 3:
                ok = u.get("active") == "inactive"
            elif ok and mode == 4:
                ok = u.get("enabled", "").startswith("enabled")
            self.table.setRowHidden(r, not ok)
            shown += 1 if ok else 0
        total = len(self.units)
        running = sum(1 for u in self.units.values() if u["active"] == "active")
        failed = sum(1 for u in self.units.values() if u["active"] == "failed")
        if not total and self.all_units and not self.chk_system.isChecked():
            self.summary.setText(_T("Власних сервісів не знайдено (створіть кнопкою «Новий сервіс»)"))
        else:
            self.summary.setText(_TF('Показано {0} з {1}  •  працює {2}  •  збійних {3}', shown, total, running, failed))

    def select_unit(self, name):
        """Вибрати сервіс у списку (запускає показ логів)."""
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).text() == name:
                self.table.selectRow(r)
                self.table.scrollToItem(self.table.item(r, 0))
                return True
        return False

    def _select_by_name(self, name):
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).text() == name:
                self.table.blockSignals(True)
                self.table.selectRow(r)
                self.table.blockSignals(False)
                return

    # ------------------------------------------------------------ selection
    def _current_name(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        it = self.table.item(rows[0].row(), 0)
        return it.text() if it else None

    def _on_selection(self):
        name = self._current_name()
        if name == self._selected:
            return
        self._selected = name
        self.sel_label.setText(name or _T("Оберіть сервіс"))
        self._update_buttons()
        self._select_timer.start()

    def _after_selection(self):
        if not self._selected:
            self.stop_stream()
            return
        self._clear_logs()
        self.restart_stream()
        self.load_details()

    def _update_buttons(self):
        has = bool(self._selected) and self._connected() and not self._busy
        for b in self.action_buttons:
            b.setEnabled(has)
        self.btn_reload.setEnabled(self._connected() and not self._busy)
        self.btn_new.setEnabled(self._connected())

    # -------------------------------------------------------------- details
    def _on_detail_tab(self, idx):
        if idx in (1, 2):
            self.load_details()

    def load_details(self):
        if not self._selected or not self._connected():
            return
        idx = self.detail_tabs.currentIndex()
        q = shlex.quote(self._selected)
        if idx == 1:
            self._run(f"systemctl status {q} --no-pager -l 2>&1", "status", None)
        elif idx == 2:
            self._run(f"systemctl cat {q} --no-pager 2>&1", "cat", None)

    def _on_detail_done(self, code, out, tag):
        if tag == "status":
            self.status_view.setPlainText(out.strip())
        elif tag == "cat":
            self.unit_view.setPlainText(out.strip())

    def _run(self, cmd, tag, sudo_pw, timeout=60, on_done=None):
        t = CmdThread(self.ssh, cmd, tag=tag, sudo_password=sudo_pw, timeout=timeout)
        t.done.connect(on_done or self._on_detail_done)
        t.problem.connect(lambda m: self.host.handle_connection_loss(m))
        self._cmd_threads.append(t)
        t.finished.connect(lambda th=t: self._cmd_threads.remove(th) if th in self._cmd_threads else None)
        t.start()
        return t

    # --------------------------------------------------------------- actions
    def _confirm_critical(self, name, action):
        if name.lower() in CRITICAL_UNITS and action in ("stop", "disable", "mask"):
            r = QMessageBox.warning(
                self, _T("Небезпечна дія"),
                _TF("«{0}» може відповідати за мережу або SSH-доступ.\nВиконання «{1}» може обірвати зв'язок із пристроєм і ви не зможете підключитись знову.\n\nПродовжити?", name, action),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            return r == QMessageBox.StandardButton.Yes
        return True

    def do_action(self, action, name=None):
        name = name or self._selected
        if not name or not self._connected() or self._busy:
            return
        if not self._confirm_critical(name, action):
            return
        pw = self.host._get_sudo_password()
        if pw is None:
            return
        self._busy = True
        self._update_buttons()
        self.summary.setText(_TF('Виконується: {0} {1}…', action, name))
        self.host.log(_TF('[СЕРВІС] sudo systemctl {0} {1}', action, name))

        def done(code, out, tag):
            self._busy = False
            self._update_buttons()
            self._apply_filter()
            low = out.lower()
            if "incorrect password" in low or "sorry, try again" in low:
                self.host._sudo_pw_cache = None
                QMessageBox.critical(self, "sudo", _T("Невірний пароль sudo."))
            elif code != 0:
                self.host.log(_TF('[ПОМИЛКА] systemctl {0} {1}: {2}', action, name, out.strip()))
                QMessageBox.critical(self, f"{action} {name}", out.strip() or _TF('Код завершення {0}', code))
            else:
                self.host.log(_TF('[УСПІХ] {0} {1}', action, name))
            QTimer.singleShot(400, lambda: (self.refresh(silent=True), self.load_details()))
            if action in ("start", "restart", "stop") and self._selected == name:
                QTimer.singleShot(600, self.restart_stream)

        self._run(f"systemctl {action} {shlex.quote(name)}", "action", pw, timeout=120, on_done=done)

    def daemon_reload(self):
        if not self._connected() or self._busy:
            return
        pw = self.host._get_sudo_password()
        if pw is None:
            return
        self._busy = True
        self._update_buttons()
        self.summary.setText(_T("Виконується: daemon-reload…"))

        def done(code, out, tag):
            self._busy = False
            self._update_buttons()
            self._apply_filter()
            if code == 0:
                self.host.log(_T("[УСПІХ] sudo systemctl daemon-reload"))
            else:
                self.host.log(_TF('[ПОМИЛКА] daemon-reload: {0}', out.strip()))
                QMessageBox.critical(self, "daemon-reload", out.strip() or _TF('Код {0}', code))
            self.refresh(silent=True)

        self._run("systemctl daemon-reload", "reload", pw, on_done=done)

    def _more_menu(self):
        if not self._selected:
            return
        m = QMenu(self)
        for label, act in ((_T("↺ Reload (перечитати конфіг)"), "reload"), ("🧯 Reset failed", "reset-failed"),
                           (_T("⛔ Mask (заборонити запуск)"), "mask"), ("✔️ Unmask", "unmask"),
                           ("✅ Enable --now", "enable --now"), ("🚫 Disable --now", "disable --now")):
            m.addAction(menu_action(label, self, lambda _=False, x=act: self.do_action(x)))
        m.exec(self.btn_more.mapToGlobal(self.btn_more.rect().bottomLeft()))

    def _context_menu(self, pos):
        it = self.table.itemAt(pos)
        if not it:
            return
        self.table.selectRow(it.row())
        m = QMenu(self)
        for label, fn in (("▶️ Start", lambda: self.do_action("start")), ("⏹️ Stop", lambda: self.do_action("stop")),
                          ("🔄 Restart", lambda: self.do_action("restart")),
                          ("✅ Enable", lambda: self.do_action("enable")),
                          ("🚫 Disable", lambda: self.do_action("disable")),
                          (_T("📝 Редагувати unit-файл"), self.edit_unit_file),
                          (_T("🧙 Редагувати в майстрі"), self.edit_in_wizard)):
            m.addAction(menu_action(label, self, lambda _=False, f=fn: f()))
        m.exec(self.table.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------- unit file
    def edit_unit_file(self):
        name = self._selected
        if not name or not self._connected():
            return

        def got_path(code, out, tag):
            path = ""
            for line in out.splitlines():
                if line.startswith("FragmentPath="):
                    path = line.split("=", 1)[1].strip()
            if not path:
                QMessageBox.information(self, _T("Unit-файл"), _TF('Для «{0}» не знайдено файлу (динамічний або відсутній unit).', name))
                return
            saved = self.host.open_editor(path)
            if saved:
                r = QMessageBox.question(
                    self, _T("Застосувати зміни"),
                    _T("Файл змінено. Виконати daemon-reload і перезапустити сервіс?"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if r == QMessageBox.StandardButton.Yes:
                    self._reload_then_restart(name)
                else:
                    self.load_details()

        self._run(f"systemctl show -p FragmentPath {shlex.quote(name)} 2>&1", "path", None, on_done=got_path)

    def _reload_then_restart(self, name):
        pw = self.host._get_sudo_password()
        if pw is None:
            return
        self._busy = True
        self._update_buttons()
        self.summary.setText(f"daemon-reload + restart {name}…")

        def done(code, out, tag):
            self._busy = False
            self._update_buttons()
            self._apply_filter()
            if code != 0:
                self.host.log(_TF('[ПОМИЛКА] {0}', out.strip()))
                QMessageBox.critical(self, _T("Помилка"), out.strip() or _TF('Код {0}', code))
            else:
                self.host.log(_TF('[УСПІХ] daemon-reload + restart {0}', name))
            QTimer.singleShot(500, lambda: (self.refresh(silent=True), self.load_details(), self.restart_stream()))

        self._run(f"sh -c {shlex.quote('systemctl daemon-reload && systemctl restart ' + shlex.quote(name))}",
                  "reload_restart", pw, timeout=120, on_done=done)

    def create_service(self):
        self.host.create_systemd_service()
        self.refresh(silent=True)

    # ---------------------------------------------------------- wizard
    def edit_in_wizard(self):
        name = self._selected
        if not name or not self._connected():
            return
        base = name[:-8] if name.endswith(".service") else name

        def got(code, out, tag):
            path = ""
            for line in out.splitlines():
                if line.startswith("FragmentPath="):
                    path = line.split("=", 1)[1].strip()
            if not path:
                QMessageBox.information(self, _T("Майстер"), _TF('Для «{0}» немає unit-файлу.', name))
                return

            def got_text(c2, o2, t2):
                if c2 != 0 or not o2.strip():
                    QMessageBox.warning(self, _T("Майстер"), _T("Не вдалося прочитати unit-файл."))
                    return
                from .service_wizard import ServiceWizardDialog
                dlg = ServiceWizardDialog(self, "", "", existing_text=o2, name=base)
                if dlg.exec() == dlg.DialogCode.Accepted:
                    self.install_unit(dlg.get_result())
            self._run(f"cat {shlex.quote(path)}", "cat", None, on_done=got_text)

        self._run(f"systemctl show -p FragmentPath {shlex.quote(name)} 2>&1", "path", None, on_done=got)

    def install_unit(self, data):
        """Записує unit (і timer) у /etc/systemd/system через sudo + base64 і застосовує."""
        if not self._connected() or self._busy:
            return
        pw = self.host._get_sudo_password()
        if pw is None:
            return
        name = data["name"]
        unit_path = f"/etc/systemd/system/{name}.service"
        parts = []

        def put(path, text):
            b64 = base64.b64encode(text.encode("utf-8")).decode()
            parts.append(f"printf %s {shlex.quote(b64)} | base64 -d > {shlex.quote(path)}")
            parts.append(f"chmod 644 {shlex.quote(path)}")
        put(unit_path, data["unit_text"])
        has_timer = bool(data.get("timer_text"))
        if has_timer:
            put(f"/etc/systemd/system/{name}.timer", data["timer_text"])
        if data.get("reload", True):
            parts.append("systemctl daemon-reload")
        target = f"{name}.timer" if has_timer else f"{name}.service"
        if data.get("enable"):
            parts.append(f"systemctl enable {shlex.quote(target)}")
        if data.get("start"):
            parts.append(f"systemctl restart {shlex.quote(target)}")
        script = " && ".join(parts)
        self._busy = True
        self._update_buttons()
        self.summary.setText(_TF('Запис {0}.service…', name))

        def done(code, out, tag):
            self._busy = False
            self._update_buttons()
            if code != 0:
                self.host.log(_TF('[ПОМИЛКА] запис сервісу: {0}', out.strip()))
                QMessageBox.critical(self, _T("Помилка створення сервісу"), out.strip() or _TF('Код {0}', code))
            else:
                self.host.log(_TF('[УСПІХ] Сервіс {0} збережено', name))
                if data.get("verify"):
                    def vdone(c, o, t):
                        if o.strip():
                            QMessageBox.warning(self, "systemd-analyze verify", o.strip()[:1500])
                    self._run(f"systemd-analyze verify {shlex.quote(unit_path)} 2>&1", "verify", None, on_done=vdone)
            self.refresh(silent=True)
            QTimer.singleShot(700, lambda: self.select_unit(f"{name}.service"))

        self._run(f"sh -c {shlex.quote(script)}", "install", pw, timeout=120, on_done=done)

    # ------------------------------------------------------------- live logs
    def _set_live(self, state):
        if state == "live":
            self.live_label.set("LIVE", "success")
        elif state == "paused":
            self.live_label.set(plain(_T("⏸ пауза")), "warning")
        else:
            self.live_label.set(plain(_T("○ зупинено")), "neutral")

    def stop_stream(self):
        self._sid += 1                      # відкидаємо запізнілі шматки старого потоку
        t = self._journal
        self._journal = None
        if t:
            try:
                t.stop()
                t.wait(1500)
            except Exception:
                pass
        self._set_live("stopped")

    def restart_stream(self):
        self.stop_stream()
        if not self._selected or not self._connected() or not self.isVisible():
            return
        pw = None
        if self.host.pass_input.text() or getattr(self.host, "_sudo_pw_cache", None):
            pw = self.host._get_sudo_password()
        lines = int(self.lines_combo.currentText())
        self._clear_logs()
        self._sid += 1
        sid = self._sid
        t = JournalThread(self.ssh, self._selected, lines, pw)
        t.chunk.connect(lambda txt, s=sid: self._on_chunk(txt) if s == self._sid else None)
        t.ended.connect(lambda reason, s=sid: self._on_stream_ended(reason) if s == self._sid else None)
        self._journal = t
        t.start()
        self._set_live("paused" if self._paused else "live")

    def _on_stream_ended(self, reason):
        self._set_live("stopped")
        if reason:
            self._append_system(reason)

    def _append_system(self, text):
        self._lines.append(f"-- {text}")
        if self._passes(f"-- {text}"):
            self.log_view.appendPlainText(f"-- {text}")

    def _passes(self, line):
        f = self.log_filter.text().strip().lower()
        if f and f not in line.lower():
            return False
        if self.chk_problems.isChecked() and not is_problem(line):
            return False
        return True

    def _on_chunk(self, text):
        lines = [l for l in text.split("\n") if l != ""]
        for l in lines:
            self._lines.append(l)
        self._pending.extend(l for l in lines if self._passes(l))

    def _flush_pending(self):
        if self._paused or not self._pending:
            return
        batch, self._pending = self._pending, []
        sb = self.log_view.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self.log_view.appendPlainText("\n".join(batch))
        if self.chk_scroll.isChecked() and (at_bottom or True):
            sb.setValue(sb.maximum())
        self._update_stats()

    def _update_stats(self):
        errs = sum(1 for l in self._lines if ERROR_RE.search(l))
        warns = sum(1 for l in self._lines if not ERROR_RE.search(l) and WARN_RE.search(l))
        self.log_stats.setText(_TF('Рядків у буфері: {0}   •   ✖ помилок: {1}   •   ⚠ попереджень: {2}', len(self._lines), errs, warns))

    def _rebuild_log(self, *_):
        self.log_view.clear()
        self._pending = []
        self.log_view.setPlainText("\n".join(l for l in self._lines if self._passes(l)))
        self.log_view.verticalScrollBar().setValue(self.log_view.verticalScrollBar().maximum())
        self._update_stats()

    def _clear_logs(self):
        self._lines.clear()
        self._pending = []
        self.log_view.clear()
        self.log_stats.setText("")

    def _toggle_pause(self):
        self._paused = not self._paused
        self.btn_pause.setIcon(FIF.PLAY if self._paused else FIF.PAUSE)
        self.btn_pause.setToolTip(plain(_T("▶ Продовжити") if self._paused else _T("⏸ Пауза")))
        if self._journal and self._journal.isRunning():
            self._set_live("paused" if self._paused else "live")

    def _save_logs(self):
        if not self._lines:
            return
        name = (self._selected or "service").replace(".service", "")
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти лог"), f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.log")
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(self._lines))
                self.host.log(_TF('[УСПІХ] Лог збережено: {0}', path))
            except Exception as e:
                QMessageBox.critical(self, _T("Помилка"), str(e))
