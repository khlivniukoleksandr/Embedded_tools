"""Вкладка «Docker» SSH-сесії: контейнери з CPU/пам'яттю, живі логи, дії, оболонка в терміналі, образи, compose."""
from core.i18n import _T, _TF
import json
import shlex
import socket
import webbrowser
from collections import deque

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView,
                             QInputDialog, QLabel, QMenu, QMessageBox, QPlainTextEdit, QSplitter, QTableWidget,
                             QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CheckBox, LineEdit, PrimaryPushButton, PushButton, SearchLineEdit,
                            StrongBodyLabel, TransparentToolButton)
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.theme import SPACE
from core.ui import Chip, copy_text, kind_color, mono_font, set_secondary, theme_changed
from .menu_icons import icon_button, menu_action, plain
from . import docker_tools as dt
from .service_manager import CmdThread, LogHighlighter, is_problem

STATE_KIND = {"running": "ok", "paused": "warn", "restarting": "warn", "exited": "dim", "created": "dim",
              "dead": "err", "removing": "warn"}


class LogStreamThread(QThread):
    """Потік виводу довготривалої команди (docker logs -f) через окремий SSH-канал."""
    chunk = pyqtSignal(str)
    ended = pyqtSignal(str)

    def __init__(self, ssh_client, cmd, sudo_password=None):
        super().__init__()
        self.ssh_client, self.cmd, self.sudo_password = ssh_client, cmd, sudo_password
        self._stop = False
        self.channel = None

    def stop(self):
        self._stop = True
        try:
            if self.channel and not self.channel.closed:
                try:
                    self.channel.send("\x03")
                except Exception:
                    pass
                self.channel.close()
        except Exception:
            pass

    def run(self):
        reason = ""
        try:
            tr = self.ssh_client.get_transport()
            if not tr or not tr.is_active():
                raise ConnectionError(_T("SSH-з'єднання неактивне"))
            self.channel = tr.open_session(timeout=10)
            self.channel.get_pty(width=250, height=50)
            cmd = self.cmd
            if self.sudo_password is not None:
                cmd = f"printf '%s\\n' {shlex.quote(self.sudo_password)} | sudo -S -p '' {dt.with_sudo(cmd)}"
            self.channel.exec_command(cmd)
            self.channel.settimeout(0.3)
            buf = ""
            while not self._stop:
                try:
                    data = self.channel.recv(16384)
                    if not data:
                        break
                    buf += data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "")
                    if "\n" in buf:
                        done, buf = buf.rsplit("\n", 1)
                        self.chunk.emit(done)
                except socket.timeout:
                    if self.channel.exit_status_ready() and not self.channel.recv_ready():
                        break
            if buf and not self._stop:
                self.chunk.emit(buf)
            if not self._stop:
                reason = _T("Потік логів завершився (контейнер зупинено?).")
        except Exception as e:
            if not self._stop:
                reason = _TF("Потік логів перервано: {0}", e)
        finally:
            try:
                if self.channel and not self.channel.closed:
                    self.channel.close()
            except Exception:
                pass
        if not self._stop:
            self.ended.emit(reason)


def _tbl(cols, stretch):
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    h = t.horizontalHeader()
    for i in range(len(cols)):
        h.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if i == stretch
                               else QHeaderView.ResizeMode.ResizeToContents)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(26)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    return t


def _it(text, color=None, data=None, sort=None):
    it = _SortItem(str(text))
    if color:
        it.setForeground(QColor(color))
    if data is not None:
        it.setData(Qt.ItemDataRole.UserRole, data)
    it.key = sort
    return it


class _SortItem(QTableWidgetItem):
    key = None

    def __lt__(self, other):
        a, b = self.key, getattr(other, "key", None)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


class RunDialog(QDialog):
    """Простий «docker run -d» з формою."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Новий контейнер"))
        self.resize(560, 420)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.image = LineEdit()
        self.image.setPlaceholderText("eclipse-mosquitto:2  /  nodered/node-red  /  homeassistant/home-assistant")
        self.name = LineEdit()
        self.ports = LineEdit()
        self.ports.setPlaceholderText("1883:1883, 8080:80")
        self.vols = LineEdit()
        self.vols.setPlaceholderText("/srv/data:/data")
        self.env = QPlainTextEdit()
        self.env.setPlaceholderText("TZ=Europe/Kyiv\nKEY=value")
        self.env.setMaximumHeight(90)
        self.restart = LineEdit()
        self.restart.setText("unless-stopped")
        self.extra = LineEdit()
        self.extra.setPlaceholderText("--network host --privileged --device /dev/ttyUSB0")
        for label, w in ((_T("Образ"), self.image), (_T("Назва"), self.name), (_T("Порти"), self.ports),
                         (_T("Томи"), self.vols), (_T("Змінні"), self.env), (_T("Перезапуск"), self.restart),
                         (_T("Додатково"), self.extra)):
            form.addRow(label, w)
        lay.addLayout(form)
        self.preview = QLabel("")
        self.preview.setWordWrap(True)
        self.preview.setFont(mono_font())
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.preview)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._ok = bb.button(QDialogButtonBox.StandardButton.Ok)
        for w in (self.image, self.name, self.ports, self.vols, self.restart, self.extra):
            w.textChanged.connect(self._update)
        self.env.textChanged.connect(self._update)
        self._update()

    def command(self):
        return dt.run_cmd(self.image.text(), self.name.text().strip(), self.ports.text(), self.env.toPlainText(),
                          self.vols.text(), self.restart.text().strip(), self.extra.text())

    def _update(self):
        ok = bool(self.image.text().strip())
        self._ok.setEnabled(ok)
        self.preview.setText(self.command().replace(" 2>&1", "") if ok else "")


class DockerPanel(QWidget):
    COLS = [_T("Контейнер"), _T("Стан"), _T("Статус"), _T("Образ"), "CPU", _T("Пам'ять"), _T("Порти"), "Compose"]

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self.conts = []
        self.sudo = False
        self.state = ""
        self.version = ""
        self._threads = []
        self._list_thread = None
        self._stream = None
        self._selected = None
        self._lines = deque(maxlen=5000)
        self._pending = []
        self._paused = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACE["sm"], 0, 0)
        root.setSpacing(SPACE["sm"])
        top = QHBoxLayout()
        top.setSpacing(SPACE["sm"])
        self.chip = Chip(_T("Не підключено"))
        top.addWidget(self.chip)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(_T("Пошук: назва, образ, проєкт…"))
        self.search.textChanged.connect(self._apply_filter)
        top.addWidget(self.search, 1)
        self.chk_running = CheckBox(_T("Лише запущені"))
        self.chk_running.toggled.connect(self._apply_filter)
        top.addWidget(self.chk_running)
        self.chk_auto = CheckBox(_T("Авто 5 с"))
        self.chk_auto.setChecked(True)
        top.addWidget(self.chk_auto)
        self.btn_refresh = icon_button(_T("🔄 Оновити"))
        self.btn_refresh.clicked.connect(lambda: self.refresh())
        top.addWidget(self.btn_refresh)
        self.btn_new = icon_button(_T("＋ Контейнер"), PrimaryPushButton)
        self.btn_new.clicked.connect(self._new_container)
        top.addWidget(self.btn_new)
        root.addLayout(top)
        self.hint = set_secondary(BodyLabel(""))
        self.hint.setWordWrap(True)
        self.hint.setVisible(False)
        root.addWidget(self.hint)
        self.btn_group = PushButton(_T("Додати користувача в групу docker"))
        self.btn_group.setVisible(False)
        self.btn_group.clicked.connect(self._add_to_group)
        root.addWidget(self.btn_group)

        split = QSplitter(Qt.Orientation.Vertical)
        up = QWidget()
        ul = QVBoxLayout(up)
        ul.setContentsMargins(0, 0, 0, 0)
        self.table = _tbl(self.COLS, 2)
        self.table.setSortingEnabled(True)
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.doubleClicked.connect(lambda *_: self._shell())
        ul.addWidget(self.table, 1)
        acts = QHBoxLayout()
        acts.setSpacing(SPACE["xs"])
        self.sel_label = StrongBodyLabel(_T("Оберіть контейнер"))
        self.sel_label.setMinimumWidth(80)
        acts.addWidget(self.sel_label, 1)
        self.act_btns = {}
        # основні дії — з підписом, решта — іконки з підказками (панель не розпирає вкладку)
        for key, text, icon in (("start", _T("▶ Старт"), FIF.PLAY), ("stop", _T("⏹ Стоп"), FIF.POWER_BUTTON),
                                ("restart", _T("🔁 Перезапуск"), FIF.SYNC), ("pause", _T("⏸ Пауза"), FIF.PAUSE),
                                ("shell", _T("🖥 Оболонка"), FIF.COMMAND_PROMPT), ("web", _T("🌐 Відкрити"), FIF.GLOBE),
                                ("rm", _T("🗑 Видалити"), FIF.DELETE)):
            if key in ("start", "stop", "restart"):
                b = PushButton(icon, plain(text))
            else:
                b = TransparentToolButton(icon)
                b.setToolTip(plain(text))
            b.clicked.connect(lambda _=False, k=key: self._button(k))
            acts.addWidget(b)
            self.act_btns[key] = b
        ul.addLayout(acts)
        split.addWidget(up)

        self.bottom = QTabWidget()
        self.bottom.setDocumentMode(True)
        self.bottom.addTab(self._build_logs(), plain(_T("📜 Логи")))
        self.inspect_view = QPlainTextEdit()
        self.inspect_view.setReadOnly(True)
        self.inspect_view.setFont(mono_font())
        self.bottom.addTab(self.inspect_view, plain(_T("🔍 Інспектор")))
        self.bottom.addTab(self._build_images(), plain(_T("💿 Образи")))
        self.bottom.addTab(self._build_compose(), "Compose")
        self.bottom.currentChanged.connect(self._on_bottom_tab)
        split.addWidget(self.bottom)
        split.setSizes([330, 330])
        root.addWidget(split, 1)

        self._auto = QTimer(self, interval=5000)
        self._auto.timeout.connect(self._auto_tick)
        self._auto.start()
        self._flush = QTimer(self, interval=150)
        self._flush.timeout.connect(self._flush_lines)
        self._flush.start()
        self._update_buttons()
        self._tab_icons()
        settings.changed.connect(self._tab_icons)

    def _tab_icons(self):
        """Іконки вкладок у кольорі поточної теми."""
        if not theme_changed(self):
            return
        for i, icon in enumerate((FIF.HISTORY, FIF.SEARCH, FIF.ALBUM, FIF.TILES)):
            self.bottom.setTabIcon(i, icon.icon())

    # ------------------------------------------------------------ лог
    def _build_logs(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, SPACE["sm"], 0, 0)
        row = QHBoxLayout()
        row.setSpacing(SPACE["xs"])
        self.log_filter = LineEdit()
        self.log_filter.setPlaceholderText(_T("Фільтр рядків…"))
        self.log_filter.textChanged.connect(self._refilter_log)
        row.addWidget(self.log_filter, 1)
        self.chk_errors = CheckBox(_T("Лише помилки"))
        self.chk_errors.toggled.connect(self._refilter_log)
        row.addWidget(self.chk_errors)
        self.btn_pause = TransparentToolButton(FIF.PAUSE)
        self.btn_pause.setToolTip(plain(_T("⏸ Пауза")))
        self.btn_pause.setCheckable(True)
        self.btn_pause.toggled.connect(self._toggle_pause)
        row.addWidget(self.btn_pause)
        b = TransparentToolButton(FIF.BROOM)
        b.setToolTip(plain(_T("🧹 Очистити")))
        b.clicked.connect(lambda: (self._lines.clear(), self.log_view.clear()))
        row.addWidget(b)
        b = TransparentToolButton(FIF.COPY)
        b.setToolTip(plain(_T("📋 Копіювати")))
        b.clicked.connect(lambda: copy_text(self.log_view.toPlainText()))
        row.addWidget(b)
        lay.addLayout(row)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(mono_font())
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._hl = LogHighlighter(self.log_view.document())
        lay.addWidget(self.log_view, 1)
        return w

    def _line_visible(self, line):
        q = self.log_filter.text().strip().lower()
        if q and q not in line.lower():
            return False
        return not self.chk_errors.isChecked() or is_problem(line)

    def _on_chunk(self, text):
        for line in text.split("\n"):
            self._lines.append(line)
            if self._line_visible(line):
                self._pending.append(line)

    def _flush_lines(self):
        if self._pending and not self._paused:
            self.log_view.appendPlainText("\n".join(self._pending))
            self._pending = []

    def _refilter_log(self, *_):
        self._pending = []
        self.log_view.setPlainText("\n".join(l for l in self._lines if self._line_visible(l)))
        self.log_view.moveCursor(self.log_view.textCursor().MoveOperation.End)

    def _toggle_pause(self, on):
        self._paused = on
        self.btn_pause.setIcon(FIF.PLAY if on else FIF.PAUSE)
        self.btn_pause.setToolTip(plain(_T("▶ Далі") if on else _T("⏸ Пауза")))

    def stop_stream(self):
        if self._stream:
            try:
                self._stream.chunk.disconnect()
                self._stream.ended.disconnect()
            except TypeError:
                pass
            self._stream.stop()
            self._threads.append(self._stream)
            s = self._stream
            s.finished.connect(lambda: self._threads.remove(s) if s in self._threads else None)
            self._stream = None

    def start_stream(self):
        self.stop_stream()
        if not self._connected() or not self._selected or self.state != "ok":
            return
        pw = self._pw()
        if pw is False:
            return
        self._lines.clear()
        self._pending = []
        self.log_view.clear()
        t = LogStreamThread(self.ssh, dt.logs_cmd(self._selected), pw)
        t.chunk.connect(self._on_chunk)
        t.ended.connect(lambda r: self._on_chunk(f"--- {r}") if r else None)
        self._stream = t
        t.start()

    # ------------------------------------------------------------ образи
    def _build_images(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, SPACE["sm"], 0, 0)
        row = QHBoxLayout()
        row.setSpacing(SPACE["xs"])
        b = icon_button(_T("🔄 Оновити"))
        b.clicked.connect(self.load_images)
        row.addWidget(b)
        b = icon_button(_T("⬇ Завантажити образ…"))
        b.clicked.connect(self._pull)
        row.addWidget(b)
        b = icon_button(_T("🗑 Видалити образ"))
        b.clicked.connect(self._rmi)
        row.addWidget(b)
        b = icon_button(_T("🧹 Прибрати непотрібне"))
        b.setToolTip(_T("Видалити зупинені контейнери й образи без тегів (docker container/image prune)"))
        b.clicked.connect(self._prune)
        row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        self.img_tbl = _tbl([_T("Образ"), _T("Тег"), "ID", _T("Розмір"), _T("Створено")], 0)
        self.img_tbl.setSortingEnabled(True)
        lay.addWidget(self.img_tbl, 1)
        self.df_label = QLabel("")
        self.df_label.setFont(mono_font())
        lay.addWidget(self.df_label)
        return w

    def load_images(self):
        if not self._ready():
            return

        def done(code, out, tag):
            rows, df = dt.parse_images(out)
            self.img_tbl.setSortingEnabled(False)
            self.img_tbl.setRowCount(0)
            for d in rows:
                r = self.img_tbl.rowCount()
                self.img_tbl.insertRow(r)
                ref = d["id"] if d["dangling"] else f"{d['repo']}:{d['tag']}"
                self.img_tbl.setItem(r, 0, _it(d["repo"], kind_color("dim") if d["dangling"] else None, ref))
                self.img_tbl.setItem(r, 1, _it(d["tag"]))
                self.img_tbl.setItem(r, 2, _it(d["id"].replace("sha256:", "")[:12]))
                self.img_tbl.setItem(r, 3, _it(d["size"]))
                self.img_tbl.setItem(r, 4, _it(d["created"]))
            self.img_tbl.setSortingEnabled(True)
            self.df_label.setText(df)
        self._run(dt.IMAGES, done)

    def _img_cur(self):
        r = self.img_tbl.currentRow()
        return self.img_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole) if r >= 0 and self.img_tbl.item(r, 0) else None

    def _pull(self):
        name, ok = QInputDialog.getText(self, _T("Завантажити образ"), _T("Образ (наприклад, eclipse-mosquitto:2):"))
        if ok and name.strip():
            self._long(dt.pull_cmd(name.strip()), _TF("docker pull {0}", name.strip()), self.load_images)

    def _rmi(self):
        ref = self._img_cur()
        if ref and QMessageBox.question(self, _T("Видалити образ"), _TF("Видалити образ {0}?", ref)) == \
                QMessageBox.StandardButton.Yes:
            self._long(dt.rmi_cmd(ref), f"docker rmi {ref}", self.load_images)

    def _prune(self):
        if QMessageBox.question(self, _T("Прибрати"), _T("Видалити всі зупинені контейнери й образи без тегів?")) == \
                QMessageBox.StandardButton.Yes:
            self._long(dt.PRUNE_CMD, "docker prune", lambda: (self.refresh(), self.load_images()))

    # ------------------------------------------------------------ compose
    def _build_compose(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, SPACE["sm"], 0, 0)
        self.cmp_tbl = _tbl([_T("Проєкт"), _T("Тека"), _T("Контейнери"), _T("Запущено")], 1)
        lay.addWidget(self.cmp_tbl, 1)
        row = QHBoxLayout()
        for act, text in (("up", _T("▶ up -d")), ("down", _T("⏹ down")), ("restart", _T("🔁 restart")),
                          ("update", _T("⬆ Оновити (pull + up)")), ("ps", "ps")):
            b = icon_button(text)
            b.clicked.connect(lambda _=False, a=act: self._compose(a))
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        return w

    def _fill_compose(self):
        projs = dt.projects(self.conts)
        self.cmp_tbl.setRowCount(0)
        for name, cs in sorted(projs.items()):
            r = self.cmp_tbl.rowCount()
            self.cmp_tbl.insertRow(r)
            d = next((c.project_dir for c in cs if c.project_dir), "")
            up = sum(1 for c in cs if c.state == "running")
            self.cmp_tbl.setItem(r, 0, _it(name, None, d))
            self.cmp_tbl.setItem(r, 1, _it(d))
            self.cmp_tbl.setItem(r, 2, _it(", ".join(c.service or c.name for c in cs)))
            self.cmp_tbl.setItem(r, 3, _it(f"{up}/{len(cs)}", kind_color("ok" if up == len(cs) else "warn" if up else "dim")))

    def _compose(self, action):
        r = self.cmp_tbl.currentRow()
        if r < 0:
            return
        name = self.cmp_tbl.item(r, 0).text()
        d = self.cmp_tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
        if not d:
            QMessageBox.information(self, "Compose", _T("Невідома тека проєкту (контейнери створено старою версією compose)."))
            return
        if action == "down" and QMessageBox.question(self, "Compose", _TF("Зупинити й видалити контейнери проєкту {0}?", name)) \
                != QMessageBox.StandardButton.Yes:
            return
        self._long(dt.compose_cmd(d, action), f"compose {action} ({name})", self.refresh)

    # ------------------------------------------------------------ з'єднання
    @property
    def ssh(self):
        return self.host.ssh_client

    def _connected(self):
        return bool(self.ssh) and not getattr(self.host, "_connection_loss_handled", False)

    def _ready(self):
        return self._connected() and self.state == "ok"

    def on_connected(self):
        self.state = ""
        self.sudo = False
        if self.isVisible():
            self.probe()

    def on_reconnected(self):
        self.on_connected()

    def on_disconnected(self):
        self.stop_stream()
        self.state = ""
        self.conts = []
        self.table.setRowCount(0)
        self.chip.set(_T("Не підключено"), "dim")
        self._selected = None
        self._update_buttons()

    def shutdown(self):
        self._auto.stop()
        self._flush.stop()
        self.stop_stream()
        for t in list(self._threads) + ([self._list_thread] if self._list_thread else []):
            try:
                t.wait(1500)
            except Exception:
                pass

    def showEvent(self, e):
        super().showEvent(e)
        if self._connected():
            if not self.state:
                self.probe()
            elif self._selected and not self._stream and self.bottom.currentIndex() == 0:
                self.start_stream()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.stop_stream()

    def _pw(self):
        """Пароль sudo, якщо docker потребує root; None — sudo не потрібен; False — скасовано."""
        if not self.sudo:
            return None
        pw = self.host._get_sudo_password()
        return False if pw is None else pw

    def _run(self, cmd, on_done, timeout=60):
        pw = self._pw()
        if pw is False:
            return None
        t = CmdThread(self.ssh, dt.with_sudo(cmd) if pw is not None else cmd, sudo_password=pw, timeout=timeout)
        t.done.connect(on_done)
        t.problem.connect(lambda m: self.host.handle_connection_loss(m))
        self._threads.append(t)
        t.finished.connect(lambda th=t: self._threads.remove(th) if th in self._threads else None)
        t.start()
        return t

    def _long(self, cmd, title, after=None):
        """Дія з виводом у журнал сесії (pull, compose, rm…)."""
        self.host.log(f"[DOCKER] {title}…")
        self.chip.set(_TF("Виконується: {0}", title), "warn")

        def done(code, out, tag):
            self._check_sudo_error(out)
            tail = "\n".join(out.strip().splitlines()[-15:])
            if code == 0:
                self.host.log(_TF("[УСПІХ] {0}", title) + (f"\n{tail}" if tail else ""))
            else:
                self.host.log(_TF("[ПОМИЛКА] {0}: {1}", title, tail))
                QMessageBox.warning(self, "Docker", tail or _TF("Код завершення {0}", code))
            self._show_state()
            if after:
                QTimer.singleShot(300, after)
        self._run(cmd, done, timeout=900)

    def _check_sudo_error(self, out):
        low = out.lower()
        if "incorrect password" in low or "sorry, try again" in low:
            self.host._sudo_pw_cache = None
            QMessageBox.critical(self, "sudo", _T("Невірний пароль sudo."))
            return True
        return False

    # ------------------------------------------------------------ стан і список
    def probe(self):
        if not self._connected():
            return
        self.chip.set(_T("Перевіряю Docker…"), "dim")

        def done(code, out, tag):
            st, ver, err = dt.probe_state(out)
            self.btn_group.setVisible(False)
            self.hint.setVisible(False)
            if st == "denied" and not self.sudo:
                self.sudo = True                    # спробуємо через sudo
                self.version = ""
                self.hint.setText(_T("Поточний користувач не в групі docker — команди виконуються через sudo. "
                                     "Щоб працювати без пароля, додайте його в групу (потім перепідключіться)."))
                self.hint.setVisible(True)
                self.btn_group.setVisible(True)
                self._run(dt.PROBE, done_sudo, timeout=30)
                return
            self._set_state(st, ver, err)

        def done_sudo(code, out, tag):
            if self._check_sudo_error(out):
                self.sudo = False
                self._set_state("denied", "", out)
                return
            st, ver, err = dt.probe_state(out)
            self._set_state(st, ver, err)

        t = CmdThread(self.ssh, dt.PROBE, timeout=30)
        t.done.connect(done)
        t.problem.connect(lambda m: self.host.handle_connection_loss(m))
        self._threads.append(t)
        t.finished.connect(lambda th=t: self._threads.remove(th) if th in self._threads else None)
        t.start()

    def _set_state(self, st, ver, err):
        self.state = st
        self.version = ver
        if st == "ok":
            self._show_state()
            self.refresh()
        elif st == "missing":
            self.chip.set(_T("Docker не встановлено"), "dim")
            self.hint.setText(_T("На цьому пристрої немає Docker. Встановлення (Debian/Ubuntu/Raspberry Pi OS): "
                                 "curl -fsSL https://get.docker.com | sh"))
            self.hint.setVisible(True)
        elif st == "denied":
            self.chip.set(_T("Немає доступу до Docker"), "err")
        else:
            self.chip.set(_T("Docker-демон не працює"), "err")
            self.hint.setText((err or "")[:300] + "\n" + _T("Запустіть: sudo systemctl start docker"))
            self.hint.setVisible(True)
        self._update_buttons()

    def _show_state(self):
        if self.state != "ok":
            return
        run = sum(1 for c in self.conts if c.state == "running")
        bad = sum(1 for c in self.conts if c.problem)
        text = f"Docker {self.version}" + (" · sudo" if self.sudo else "")
        if self.conts:
            text += _TF(" · запущено {0}/{1}", run, len(self.conts))
        if bad:
            text += _TF(" · проблем: {0}", bad)
        self.chip.set(text, "err" if bad else "ok")

    def _auto_tick(self):
        if self.chk_auto.isChecked() and self.isVisible() and self._ready():
            self.refresh(silent=True)

    def refresh(self, silent=False):
        if not self._ready() or (self._list_thread and self._list_thread.isRunning()):
            return
        if not silent:
            self.btn_refresh.setEnabled(False)
        self._list_thread = self._run(dt.LIST, self._on_list, timeout=40)

    def _on_list(self, code, out, tag):
        self.btn_refresh.setEnabled(True)
        conts, err = dt.parse_list(out)
        if not conts and err and code != 0:
            self.chip.set(_T("Помилка Docker"), "err")
            self.hint.setText(err[:400])
            self.hint.setVisible(True)
            return
        self.conts = conts
        self._fill_table()
        self._fill_compose()
        self._show_state()

    def _fill_table(self):
        sel = self._selected
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for c in self.conts:
            r = self.table.rowCount()
            self.table.insertRow(r)
            kind = "err" if c.problem else STATE_KIND.get(c.state, "dim")
            self.table.setItem(r, 0, _it(c.name, None, c.name))
            self.table.setItem(r, 1, _it(c.state, kind_color(kind)))
            self.table.setItem(r, 2, _it(c.status, kind_color("err") if c.problem else None))
            self.table.setItem(r, 3, _it(c.image))
            cpu = dt.percent(c.cpu)
            self.table.setItem(r, 4, _it(c.cpu, kind_color("warn") if cpu and cpu > 80 else None, sort=cpu or 0.0))
            self.table.setItem(r, 5, _it(c.mem.split("/")[0].strip() if c.mem else "", None,
                                         sort=dt.percent(c.mem_perc) or 0.0))
            self.table.setItem(r, 6, _it(", ".join(f"{h}→{p}" for h, p in c.web_ports()) or ""))
            self.table.setItem(r, 7, _it(f"{c.project}/{c.service}" if c.project else ""))
            self.table.item(r, 0).setToolTip(c.id[:12])
        self.table.setSortingEnabled(True)
        self._apply_filter()
        if sel:
            self._select(sel)

    def _apply_filter(self, *_):
        q = self.search.text().strip().lower()
        only = self.chk_running.isChecked()
        for r in range(self.table.rowCount()):
            txt = " ".join(self.table.item(r, c).text().lower() for c in (0, 2, 3, 7) if self.table.item(r, c))
            st = self.table.item(r, 1).text() if self.table.item(r, 1) else ""
            self.table.setRowHidden(r, (bool(q) and q not in txt) or (only and st != "running"))

    def _select(self, name):
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) == name:
                self.table.blockSignals(True)
                self.table.selectRow(r)
                self.table.blockSignals(False)
                return

    def _cont(self, name=None):
        name = name or self._selected
        return next((c for c in self.conts if c.name == name), None)

    def _on_selection(self):
        rows = self.table.selectionModel().selectedRows()
        r = rows[0].row() if rows else -1
        name = self.table.item(r, 0).data(Qt.ItemDataRole.UserRole) if r >= 0 and self.table.item(r, 0) else None
        if name == self._selected:
            return
        self._selected = name
        self._update_buttons()
        self.inspect_view.clear()
        if self.bottom.currentIndex() == 0:
            self.start_stream()
        elif self.bottom.currentIndex() == 1:
            self.load_inspect()

    def _on_bottom_tab(self, idx):
        if idx == 0:
            if self._selected and not self._stream:
                self.start_stream()
        else:
            self.stop_stream()
        if idx == 1:
            self.load_inspect()
        elif idx == 2:
            self.load_images()

    def load_inspect(self):
        if not self._ready() or not self._selected:
            return

        def done(code, out, tag):
            try:
                data = json.loads(out[out.index("["):])
                text = json.dumps(data[0] if len(data) == 1 else data, indent=2, ensure_ascii=False)
            except (ValueError, IndexError):
                text = out
            self.inspect_view.setPlainText(text)
        self._run(dt.inspect_cmd(self._selected), done)

    def _update_buttons(self):
        c = self._cont()
        ok = self._ready() and c is not None
        running = ok and c.state == "running"
        paused = ok and c.state == "paused"
        self.act_btns["start"].setEnabled(ok and c.state in ("exited", "created", "dead"))
        self.act_btns["stop"].setEnabled(running or paused or (ok and c.state == "restarting"))
        self.act_btns["restart"].setEnabled(ok)
        self.act_btns["pause"].setEnabled(running or paused)
        self.act_btns["pause"].setIcon(FIF.PLAY if paused else FIF.PAUSE)
        self.act_btns["pause"].setToolTip(plain(_T("▶ Продовжити") if paused else _T("⏸ Пауза")))
        self.act_btns["shell"].setEnabled(running)
        self.act_btns["web"].setEnabled(running and bool(c.web_ports()))
        self.act_btns["rm"].setEnabled(ok)
        self.btn_new.setEnabled(self._ready())
        self.btn_refresh.setEnabled(self._ready())
        self.sel_label.setText(c.name if c else _T("Оберіть контейнер"))

    # ------------------------------------------------------------ дії
    def _button(self, key):
        c = self._cont()
        if not c:
            return
        if key == "pause":
            self.action("unpause" if c.state == "paused" else "pause")
        elif key == "shell":
            self._shell()
        elif key == "web":
            self._open_web(c)
        elif key == "rm":
            self._remove(c)
        else:
            self.action(key)

    def action(self, act, name=None):
        name = name or self._selected
        if not name:
            return
        self._long(dt.action_cmd(act, name), f"docker {act} {name}",
                   lambda: (self.refresh(), self.start_stream() if act in ("start", "restart") else None))

    def _remove(self, c):
        box = QMessageBox(QMessageBox.Icon.Warning, _T("Видалити контейнер"),
                          _TF("Видалити контейнер {0}? Дані всередині нього (не в томах) буде втрачено.", c.name),
                          parent=self)
        b_rm = box.addButton(_T("Видалити"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        chk = CheckBox(_T("Разом з анонімними томами"))
        box.setCheckBox(chk)
        box.exec()
        if box.clickedButton() is b_rm:
            self.stop_stream()
            self._long(dt.remove_cmd(c.name, force=c.state == "running", volumes=chk.isChecked()),
                       f"docker rm {c.name}", self.refresh)

    def _shell(self):
        c = self._cont()
        if not c or c.state != "running":
            return
        if hasattr(self.host, "terminal_send_line"):
            self.host.terminal_send_line(dt.exec_shell_cmd(c.name, self.sudo))

    def _open_web(self, c):
        ports = c.web_ports()
        if not ports:
            return
        host = self.host.host_input.text().strip()
        hp = next((h for h, p in ports if p in (80, 8080, 3000, 1880, 8123, 9000)), ports[0][0])
        webbrowser.open(f"http://{host}:{hp}/")

    def _new_container(self):
        dlg = RunDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._long(dlg.command(), f"docker run {dlg.image.text().strip()}", self.refresh)

    def _add_to_group(self):
        pw = self.host._get_sudo_password()
        if pw is None:
            return

        def done(code, out, tag):
            if self._check_sudo_error(out):
                return
            if code == 0:
                QMessageBox.information(self, "Docker", _T("Користувача додано в групу docker. Перепідключіться до "
                                                           "пристрою, щоб права почали діяти."))
            else:
                QMessageBox.warning(self, "Docker", out.strip())
        t = CmdThread(self.ssh, "sh -c 'usermod -aG docker \"$SUDO_USER\"'", sudo_password=pw, timeout=30)
        t.done.connect(done)
        self._threads.append(t)
        t.finished.connect(lambda th=t: self._threads.remove(th) if th in self._threads else None)
        t.start()

    def _menu(self, pos):
        c = self._cont()
        if not c:
            return
        m = QMenu(self.table)
        if c.state in ("exited", "created", "dead"):
            m.addAction(menu_action(_T("▶ Старт"), m, lambda: self.action("start")))
        else:
            m.addAction(menu_action(_T("⏹ Стоп"), m, lambda: self.action("stop")))
        m.addAction(menu_action(_T("🔁 Перезапуск"), m, lambda: self.action("restart")))
        if c.state == "running":
            m.addAction(menu_action(_T("🖥 Оболонка в терміналі"), m, self._shell))
        if c.web_ports():
            m.addAction(menu_action(_T("🌐 Відкрити в браузері"), m, lambda: self._open_web(c)))
        m.addSeparator()
        m.addAction(menu_action(_T("📋 Копіювати назву"), m, lambda: copy_text(c.name)))
        m.addAction(menu_action(_T("📋 Копіювати ID"), m, lambda: copy_text(c.id[:12])))
        m.addAction(menu_action(_T("📋 Копіювати команду логів"), m, lambda: copy_text(dt.logs_cmd(c.name, follow=True))))
        m.addSeparator()
        m.addAction(menu_action(_T("🗑 Видалити…"), m, lambda: self._remove(c)))
        m.exec(self.table.viewport().mapToGlobal(pos))
