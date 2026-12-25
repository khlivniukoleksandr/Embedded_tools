"""Сторінка «Збірка»: профілі проєктів, Зібрати → Прошити → Монітор, помилки компілятора з переходом у редактор,
зміна розміру прошивки відносно попередньої збірки."""
from core.i18n import _T, _TF
import os
import subprocess
import time

from PyQt6.QtCore import QProcess, QProcessEnvironment, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
                             QListWidget, QListWidgetItem, QMessageBox, QSizePolicy, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
                             QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PrimaryPushButton, PushButton, ToolButton)

from core.ui import (Card, EmptyState, LogView, PageHeader, StatusBadge, human_size, kind_color, mono_font,
                     set_secondary)
from firmware.common import PortPicker
from . import model as m

BAUDS = ["9600", "57600", "115200", "230400", "460800", "921600", "1500000", "2000000"]


class _SizeJob(QThread):
    done = pyqtSignal(object, str)

    def __init__(self, new_elf, prev_elf):
        super().__init__()
        self.new_elf, self.prev_elf = new_elf, prev_elf

    def run(self):
        try:
            from serial_tools.devtools.elf_size import analyze, diff
            a = analyze(self.new_elf, with_files=False)
            b = analyze(self.prev_elf, with_files=False) if self.prev_elf else None
            self.done.emit({"new": a, "prev": b, "diff": diff(b, a) if b else []}, "")
        except Exception as e:   # ELF без символів, не той формат тощо
            self.done.emit(None, f"{type(e).__name__}: {e}")


def _delta(v):
    if not v:
        return "±0"
    return ("+" if v > 0 else "−") + human_size(abs(v))


class BuildPage(QWidget):
    request_flash = pyqtSignal(str, str)          # family, шлях (папка збірки або файл)
    open_monitor = pyqtSignal(str, int, str)      # port, baud, elf

    def __init__(self, parent=None):
        super().__init__(parent)
        self.projects = m.load_projects()
        self.cur = None
        self.proc = None
        self.steps = []
        self.t0 = 0.0
        self._size_job = None
        self._loading = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        lay.addWidget(PageHeader("🛠", _T("Збірка"),
                                 _T("Профілі проєктів PlatformIO / ESP-IDF / CMake / Make: зібрати, прошити і відкрити "
                                 "монітор однією кнопкою, помилки з переходом у редактор, зміна розміру прошивки")))
        split = QSplitter(Qt.Orientation.Horizontal)

        # ---- список проєктів ----
        left = Card(_T("Проєкти"))
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        self.list.setMinimumWidth(220)
        self.list_empty = EmptyState(FIF.FOLDER_ADD, _T("Проєктів ще немає"),
                                     _T("Додайте папку з platformio.ini, CMakeLists.txt або Makefile — систему "
                                        "збірки буде визначено автоматично."))
        self.list_empty.layout().setContentsMargins(4, 8, 4, 8)
        self.list_stack = QStackedWidget()
        self.list_stack.addWidget(self.list_empty)
        self.list_stack.addWidget(self.list)
        left.body.addWidget(self.list_stack, 1)
        r = QHBoxLayout()
        b = PrimaryPushButton(FIF.FOLDER_ADD, _T("Додати папку"))
        b.clicked.connect(self.add_project)
        r.addWidget(b, 1)
        b = ToolButton(FIF.DELETE)
        b.setToolTip(_T("Прибрати проєкт зі списку (файли не видаляються)"))
        b.clicked.connect(self.remove_project)
        r.addWidget(b)
        left.body.addLayout(r)
        split.addWidget(left)

        # ---- праворуч ----
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        rl.setSpacing(10)
        cfg = Card(_T("Налаштування проєкту"))
        top = QHBoxLayout()
        self.lbl_folder = set_secondary(CaptionLabel(""))
        self.lbl_folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(self.lbl_folder, 1)
        self.chip_tool = StatusBadge("", "neutral")
        self.chip_tool.hide()
        top.addWidget(self.chip_tool)
        b = PushButton(FIF.FOLDER, _T("Відкрити папку"))
        b.clicked.connect(lambda: self.cur and self._open_path(self.cur.folder))
        top.addWidget(b)
        cfg.body.addLayout(top)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        self.ed_name = LineEdit()
        self.ed_name.textChanged.connect(self._changed)
        form.addRow(_T("Назва:"), self.ed_name)
        row = QHBoxLayout()
        self.cmb_system = ComboBox()
        for k, v in m.SYSTEMS.items():
            self.cmb_system.addItem(v, userData=k)
        self.cmb_system.currentIndexChanged.connect(self._changed)
        row.addWidget(self.cmb_system)
        self.cmb_env = EditableComboBox()
        self.cmb_env.setPlaceholderText(_T("env / тип збірки"))
        self.cmb_env.currentTextChanged.connect(self._changed)
        self.cmb_env.setMinimumWidth(160)
        row.addWidget(self.cmb_env)
        self.cmb_family = ComboBox()
        for k, v in m.FAMILIES.items():
            self.cmb_family.addItem(v, userData=k)
        self.cmb_family.currentIndexChanged.connect(self._changed)
        row.addWidget(self.cmb_family)
        row.addStretch(1)
        form.addRow(_T("Система:"), row)
        self.ed_build = LineEdit()
        self.ed_build.setFont(mono_font(10))
        self.ed_build.textChanged.connect(self._changed)
        form.addRow(_T("Збірка:"), self.ed_build)
        self.ed_clean = LineEdit()
        self.ed_clean.setFont(mono_font(10))
        self.ed_clean.textChanged.connect(self._changed)
        form.addRow(_T("Очищення:"), self.ed_clean)
        row = QHBoxLayout()
        self.cmb_flash = ComboBox()
        for k, v in m.FLASH_MODES.items():
            self.cmb_flash.addItem(v, userData=k)
        self.cmb_flash.currentIndexChanged.connect(self._changed)
        row.addWidget(self.cmb_flash, 1)
        form.addRow(_T("Прошивка:"), row)
        self.ed_flash = LineEdit()
        self.ed_flash.setFont(mono_font(10))
        self.ed_flash.setPlaceholderText(_T("напр. st-flash --reset write build/app.bin 0x08000000   ({port}, {baud})"))
        self.ed_flash.textChanged.connect(self._changed)
        form.addRow(_T("Команда прошивки:"), self.ed_flash)
        row = QHBoxLayout()
        self.port = PortPicker()
        self.port.combo.setMinimumWidth(200)    # інакше прапорець «Монітор після прошивки» обрізається
        self.port.combo.currentTextChanged.connect(self._changed)
        row.addWidget(self.port, 1)
        self.cmb_baud = EditableComboBox()
        self.cmb_baud.addItems(BAUDS)
        self.cmb_baud.setFixedWidth(120)
        self.cmb_baud.currentTextChanged.connect(self._changed)
        row.addWidget(self.cmb_baud)
        self.chk_monitor = CheckBox(_T("Монітор після прошивки"))
        self.chk_monitor.stateChanged.connect(self._changed)
        row.addWidget(self.chk_monitor)
        form.addRow(_T("Порт:"), row)
        cfg.body.addLayout(form)
        rl.addWidget(cfg)

        act = QHBoxLayout()
        self.btn_build = PrimaryPushButton(FIF.PLAY, _T("Зібрати"))
        self.btn_build.clicked.connect(lambda: self.run(["build"]))
        self.btn_flash = PushButton(FIF.SEND, _T("Зібрати і прошити"))
        self.btn_flash.clicked.connect(lambda: self.run(["build", "flash"]))
        self.btn_all = PushButton(FIF.SEND, _T("Зібрати → Прошити → Монітор"))
        self.btn_all.setToolTip(_T("Монітор відкриється з ELF цієї збірки — падіння (backtrace) розшифруються автоматично"))
        self.btn_all.clicked.connect(lambda: self.run(["build", "flash", "monitor"]))
        self.btn_clean = PushButton(FIF.BROOM, _T("Очистити"))
        self.btn_clean.clicked.connect(lambda: self.run(["clean"]))
        self.btn_stop = PushButton(FIF.CLOSE, _T("Стоп"))
        self.btn_stop.clicked.connect(self.stop)
        self.btn_stop.setEnabled(False)
        for b in (self.btn_build, self.btn_flash, self.btn_all, self.btn_clean, self.btn_stop):
            act.addWidget(b)
        act.addStretch(1)
        rl.addLayout(act)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        # стан збірки — праворуч від вкладок виводу
        self.chip_state = StatusBadge(_T("Очікування"), "neutral")
        self.tabs.setCornerWidget(self.chip_state, Qt.Corner.TopRightCorner)
        self.log = LogView()
        self.log.setPlaceholderText(_T("Вивід збірки з'явиться тут. Помилки компілятора збираються на вкладці "
                                       "«Проблеми» — подвійний клік відкриє файл у редакторі."))
        self.tabs.addTab(self.log, _T("Вивід"))
        self.diag = QTableWidget(0, 3)
        self.diag.setHorizontalHeaderLabels(["", _T("Файл:рядок"), _T("Повідомлення")])
        dh = self.diag.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.diag.verticalHeader().setVisible(False)
        self.diag.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.diag.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.diag.setWordWrap(True)
        self.diag.cellDoubleClicked.connect(self._open_diag)
        self.diag.setToolTip(_T("Подвійний клік — відкрити файл на цьому рядку в редакторі"))
        self.tabs.addTab(self.diag, _T("Проблеми"))
        size = QWidget()
        sl = QVBoxLayout(size)
        sl.setContentsMargins(0, 8, 0, 0)
        self.size_row = QHBoxLayout()
        sl.addLayout(self.size_row)
        self.size_note = CaptionLabel(_T("Після успішної збірки тут з'явиться розмір Flash/RAM і різниця з попередньою збіркою."))
        set_secondary(self.size_note)
        self.size_note.setWordWrap(True)
        sl.addWidget(self.size_note)
        self.size_tbl = QTableWidget(0, 4)
        self.size_tbl.setHorizontalHeaderLabels([_T("Символ"), _T("Було"), _T("Стало"), _T("Різниця")])
        sh = self.size_tbl.horizontalHeader()
        sh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3):
            sh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.size_tbl.verticalHeader().setVisible(False)
        self.size_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.size_tbl.setFont(mono_font(10))
        sl.addWidget(self.size_tbl, 1)
        self.tabs.addTab(size, _T("Розмір"))
        rl.addWidget(self.tabs, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 4)
        # бажана висота тіла не роздуває сторінку (інакше на 1366×768 з'являється прокрутка) — лише мінімум
        split.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        split.setMinimumHeight(split.minimumSizeHint().height())
        lay.addWidget(split, 1)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(lambda: m.save_projects(self.projects))
        self._tick = QTimer(self)
        self._tick.setInterval(500)
        self._tick.timeout.connect(self._update_elapsed)
        self._fill_list()
        self._set_enabled()

    # ------------------------------ список ------------------------------
    def _fill_list(self, select=None):
        self.list_stack.setCurrentWidget(self.list if self.projects else self.list_empty)
        self.list.blockSignals(True)
        self.list.clear()
        for p in self.projects:
            icon = "✔" if p.last_ok else "✖" if p.last_ok is False else "•"
            it = QListWidgetItem(f"{icon}  {p.name}")
            it.setToolTip(p.folder)
            if p.last_ok is False:
                it.setForeground(QColor(kind_color("err")))
            self.list.addItem(it)
        self.list.blockSignals(False)
        if self.projects:
            idx = next((i for i, p in enumerate(self.projects) if p.id == select), None)
            if idx is None:
                idx = max(0, min(self.list.currentRow(), len(self.projects) - 1))
            self.list.setCurrentRow(idx)
            self._select(idx)
        else:
            self._select(-1)

    def add_project(self, folder=None):
        folder = folder or QFileDialog.getExistingDirectory(self, _T("Папка проєкту прошивки"))
        if not folder:
            return
        folder = os.path.abspath(folder)
        for p in self.projects:
            if p.folder == folder:
                self._fill_list(p.id)
                return
        system, fam, hint = m.detect_system(folder)
        p = m.Project(name=os.path.basename(folder.rstrip(os.sep)) or folder, folder=folder, system=system,
                      family=fam if fam != "other" else "esp32")
        if system == "pio":
            envs = m.pio_envs(folder)
            p.env = envs[0] if envs else ""
        p.flash_mode = "tool" if system in ("pio", "idf") else "page" if fam in ("esp32", "stm32") else "custom"
        self.projects.append(p)
        m.save_projects(self.projects)
        self._fill_list(p.id)
        self.log.log(_TF('Додано проєкт «{0}»: {1}', p.name, hint), "info")
        return p

    def remove_project(self):
        if not self.cur:
            return
        if QMessageBox.question(self, _T("Прибрати проєкт?"), _TF('Прибрати «{0}» зі списку? Файли проєкту не видаляються.', self.cur.name)) \
                != QMessageBox.StandardButton.Yes:
            return
        self.projects = [p for p in self.projects if p.id != self.cur.id]
        m.save_projects(self.projects)
        self.cur = None
        self._fill_list()

    def _select(self, row):
        self.cur = self.projects[row] if 0 <= row < len(self.projects) else None
        p = self.cur
        self._loading = True
        try:
            if not p:
                self.lbl_folder.setText(_T("Додайте папку проєкту — систему збірки буде визначено автоматично"))
                self.chip_tool.set("", "dim")
                self.chip_tool.hide()
                return
            self.lbl_folder.setText(p.folder)
            self.ed_name.setText(p.name)
            self.cmb_system.setCurrentIndex(max(0, self.cmb_system.findData(p.system)))
            self.cmb_env.clear()
            envs = m.pio_envs(p.folder) if p.system == "pio" else ["Debug", "Release", "MinSizeRel"] \
                if p.system == "cmake" else []
            self.cmb_env.addItems(envs)
            self.cmb_env.setText(p.env)
            self.cmb_family.setCurrentIndex(max(0, self.cmb_family.findData(p.family)))
            self.cmb_flash.setCurrentIndex(max(0, self.cmb_flash.findData(p.flash_mode)))
            self.ed_build.setText(p.build_cmd)
            self.ed_clean.setText(p.clean_cmd)
            self.ed_flash.setText(p.flash_cmd)
            if p.port:
                self.port.set_port(p.port)
            self.cmb_baud.setText(str(p.baud))
            self.chk_monitor.setChecked(p.monitor_after)
        finally:
            self._loading = False
        self._refresh_hints()
        self._set_enabled()

    def _changed(self, *_):
        if self._loading or not self.cur:
            return
        p = self.cur
        old_system = p.system
        p.name = self.ed_name.text().strip() or os.path.basename(p.folder)
        p.system = self.cmb_system.currentData()
        p.env = self.cmb_env.text().strip()
        p.family = self.cmb_family.currentData()
        p.flash_mode = self.cmb_flash.currentData()
        p.build_cmd = self.ed_build.text().strip()
        p.clean_cmd = self.ed_clean.text().strip()
        p.flash_cmd = self.ed_flash.text().strip()
        p.port = self.port.port()
        try:
            p.baud = int(self.cmb_baud.text())
        except ValueError:
            pass
        p.monitor_after = self.chk_monitor.isChecked()
        it = self.list.currentItem()
        if it:
            it.setText(it.text()[:3] + p.name)
        self._refresh_hints()
        if old_system != p.system:
            self._select(self.list.currentRow())
        self._save_timer.start()

    def _refresh_hints(self):
        p = self.cur
        if not p:
            return
        b, c, f = m.default_commands(p)
        self.ed_build.setPlaceholderText(b or _T("команда збірки, напр. ./build.sh"))
        self.ed_clean.setPlaceholderText(c or _T("команда очищення (необов'язково)"))
        self.ed_flash.setEnabled(p.flash_mode == "custom")
        self.cmb_env.setEnabled(p.system in ("pio", "cmake"))
        ok, text = m.tool_status(p.system)
        if p.system == "custom":
            self.chip_tool.set(_T("своя команда"), "dim")
        else:
            self.chip_tool.set(m.SYSTEMS[p.system], "ok" if ok else "err")
        self.chip_tool.show()
        self.chip_tool.setToolTip(text)
        if p.flash_mode == "tool" and p.system not in ("pio", "idf"):
            self.cmb_flash.setToolTip(_T("Для CMake/Make немає стандартної команди прошивки — оберіть сторінку "
                                      "ESP32/STM32 або свою команду"))
        else:
            self.cmb_flash.setToolTip("")

    # ------------------------------ запуск ------------------------------
    def busy(self):
        return self.proc is not None

    def _set_enabled(self):
        idle = not self.busy() and self.cur is not None
        for b in (self.btn_build, self.btn_flash, self.btn_all, self.btn_clean):
            b.setEnabled(idle)
        self.btn_stop.setEnabled(self.busy())
        if self.cur:
            can_flash = self.cur.flash_mode != "none"
            self.btn_flash.setEnabled(idle and can_flash)
            self.btn_all.setEnabled(idle and can_flash)

    def run(self, steps):
        if not self.cur or self.busy():
            return
        self._changed()
        self.steps = list(steps)
        if "flash" in self.steps and "monitor" not in self.steps and self.cur.monitor_after:
            self.steps.append("monitor")
        self.diag.setRowCount(0)
        self.log.clear()
        self._diag_count = {"error": 0, "warning": 0}
        self.tabs.setTabText(1, _T("⚠ Проблеми"))
        self.tabs.setCurrentIndex(0)
        self._next_step()

    def _next_step(self):
        p = self.cur
        if not self.steps:
            self._finish(True)
            return
        step = self.steps.pop(0)
        build, clean, flash = m.commands(p)
        if step == "build":
            ok, text = m.tool_status(p.system)
            if not ok:
                self.log.log(text, "err")
                self._finish(False)
                return
            if not build:
                self.log.log(_T("Не задано команду збірки"), "err")
                self._finish(False)
                return
            self._start(build, _T("Збірка"), step)
        elif step == "clean":
            if not clean:
                self.log.log(_T("Для цієї системи немає команди очищення"), "warn")
                self._finish(True)
                return
            self._start(clean, _T("Очищення"), step)
        elif step == "flash":
            if p.flash_mode == "none":
                self._next_step()
            elif p.flash_mode == "page" or (p.flash_mode == "tool" and not flash):
                art = m.artifacts(p)
                target = m.flash_target(p, art)
                if not target:
                    self.log.log(_T("Не знайдено файлів прошивки після збірки"), "err")
                    self._finish(False)
                    return
                fam = p.family if p.family in ("esp32", "stm32") else "esp32"
                self.log.log(_TF('Відкриваю сторінку {0} з {1} — натисніть «Прошити» там', m.FAMILIES[fam], target), "info")
                self.steps = []      # далі користувач продовжує на сторінці прошивки
                self.request_flash.emit(fam, target)
                self._finish(True)
            else:
                if "{port}" in flash and not p.port:
                    self.log.log(_T("Оберіть порт для прошивки"), "err")
                    self._finish(False)
                    return
                self._start(m.fill(flash, p), _T("Прошивка"), step)
        elif step == "monitor":
            art = m.artifacts(p)
            self.log.log(_TF('Відкриваю Serial-монітор {0} @ {1}', p.port or '', p.baud), "info")
            self.open_monitor.emit(p.port or "", int(p.baud), art.get("elf") or "")
            self._next_step()

    def _start(self, cmd, title, step):
        self._step = step
        self._title = title
        self.log.log(f"▶ {title}: {cmd}", "dim")
        self.chip_state.set(f"{title}…", "accent")
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(self.cur.folder)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("FORCE_COLOR", "0")
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("TERM", "dumb")
        self.proc.setProcessEnvironment(env)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._done)
        self.proc.errorOccurred.connect(self._error)
        self._buf = b""
        self.t0 = time.time()
        self._tick.start()
        self._set_enabled()
        self.proc.start("bash", ["-lc", cmd])

    def _read(self):
        self._buf += bytes(self.proc.readAllStandardOutput())
        *lines, self._buf = self._buf.split(b"\n")
        for raw in lines:
            self._line(raw.decode("utf-8", errors="replace").rstrip("\r"))

    def _line(self, text):
        clean = m.strip_ansi(text)
        if "\r" in clean:
            clean = clean.split("\r")[-1]
        if not clean.strip():
            return
        self.log.log(clean, m.line_kind(clean), stamp=False)
        d = m.parse_diag(clean, self.cur.folder if self.cur else "")
        if d and d.severity in ("error", "warning", "note"):
            self._add_diag(d)

    def _add_diag(self, d):
        if d.severity in self._diag_count:
            self._diag_count[d.severity] += 1
        r = self.diag.rowCount()
        self.diag.insertRow(r)
        icon = {"error": "✖", "warning": "⚠", "note": "ℹ"}.get(d.severity, "")
        col = kind_color({"error": "err", "warning": "warn"}.get(d.severity, "dim"))
        a = QTableWidgetItem(icon)
        a.setForeground(QColor(col))
        loc = f"{os.path.relpath(d.file, self.cur.folder) if d.file and self.cur else d.file}:{d.line}" \
            if d.file else _T("лінкер")
        b = QTableWidgetItem(loc)
        b.setData(Qt.ItemDataRole.UserRole, (d.file, d.line, d.col))
        c = QTableWidgetItem(d.message)
        c.setForeground(QColor(col))
        for i, it in enumerate((a, b, c)):
            self.diag.setItem(r, i, it)
        e, w = self._diag_count["error"], self._diag_count["warning"]
        self.tabs.setTabText(1, _TF('⚠ Проблеми ({0} / {1})', e, w) if (e or w) else _T("⚠ Проблеми"))

    def _error(self, err):
        if err == QProcess.ProcessError.FailedToStart:
            self.log.log(_T("Не вдалося запустити bash"), "err")
            self._cleanup_proc()
            self._finish(False)

    def _done(self, code, status):
        if self._buf:
            self._line(self._buf.decode("utf-8", errors="replace"))
            self._buf = b""
        crashed = status == QProcess.ExitStatus.CrashExit
        self._cleanup_proc()
        dt = time.time() - self.t0
        if code == 0 and not crashed:
            self.log.log(_TF('✔ {0} — готово за {1:.1f} с', self._title, dt), "ok")
            if self._step == "build":
                self._after_build()
            self._next_step()
        else:
            self.log.log(_TF('✖ {0}: {1} ({2:.1f} с)', self._title, _T('перервано') if crashed else _TF('код виходу {0}', code), dt), "err")
            if self._diag_count.get("error"):
                self.tabs.setCurrentIndex(1)
            self._finish(False)

    def _cleanup_proc(self):
        if self.proc:
            self.proc.deleteLater()
        self.proc = None
        self._tick.stop()

    def stop(self):
        if self.proc:
            self.steps = []
            self.proc.terminate()
            QTimer.singleShot(3000, lambda: self.proc and self.proc.kill())

    def _finish(self, ok):
        self.steps = []
        p = self.cur
        if p and getattr(self, "_step", "") in ("build", "flash", "monitor"):
            p.last_build = m.stamp()
            p.last_ok = ok
            m.save_projects(self.projects)
            it = self.list.currentItem()
            if it:
                it.setText(("✔  " if ok else "✖  ") + p.name)
                it.setForeground(QColor(kind_color("err")) if not ok else self.palette().text().color())
        self.chip_state.set(_T("Успішно") if ok else _T("Помилка"), "ok" if ok else "err")
        self._set_enabled()

    def _update_elapsed(self):
        if self.proc:
            self.chip_state.set(_TF('{0}… {1:.0f} с', self._title, time.time() - self.t0), "accent")

    # ------------------------------ після збірки ------------------------------
    def _after_build(self):
        art = m.artifacts(self.cur)
        elf = art.get("elf")
        if art.get("flash_dir") or elf:
            self.log.log(_T("Артефакти: ") + ", ".join(f"{k}={os.path.relpath(v, self.cur.folder)}"
                                                   for k, v in art.items() if v), "dim")
        if not elf or not os.path.isfile(elf):
            self.size_note.setText(_T("ELF-файл після збірки не знайдено — розмір не порахувати."))
            return
        try:
            prev = m.keep_snapshot(self.cur, elf)
        except OSError as e:
            self.size_note.setText(_TF('Не вдалося зберегти знімок: {0}', e))
            return
        last = os.path.join(m.snapshot_dir(self.cur), "last.elf")
        self.size_note.setText(_T("⏳ Аналіз ELF…"))
        self._size_job = _SizeJob(last, prev)
        self._size_job.done.connect(self._show_size)
        self._size_job.start()

    def _show_size(self, res, err):
        while self.size_row.count():
            it = self.size_row.takeAt(0)
            if it.widget():
                it.widget().hide()
                it.widget().deleteLater()
        if err or not res:
            self.size_note.setText(_TF('Не вдалося проаналізувати ELF: {0}', err))
            return
        new, prev = res["new"]["totals"], (res["prev"] or {}).get("totals")
        for key, title in (("flash", "Flash"), ("ram", "RAM"), ("code", _T("Код")), ("rodata", _T("Константи")),
                           ("data", ".data"), ("bss", ".bss")):
            d = new[key] - prev[key] if prev else None
            kind = "dim" if not d else "warn" if d > 0 else "ok"
            txt = f"{title}: {human_size(new[key])}" + (f"  ({_delta(d)})" if prev else "")
            self.size_row.addWidget(StatusBadge(txt, kind, dot=False))
        self.size_row.addStretch(1)
        rows = res["diff"][:60]
        self.size_tbl.setRowCount(len(rows))
        for i, (name, typ, old, newv, delta) in enumerate(rows):
            vals = (("ƒ " if typ == "func" else "▪ ") + name, human_size(old) if old else "—",
                    human_size(newv) if newv else "—", _delta(delta))
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 3:
                    it.setForeground(QColor(kind_color("warn" if delta > 0 else "ok")))
                self.size_tbl.setItem(i, c, it)
        if prev:
            self.size_note.setText(_TF('Порівняння з попередньою збіркою цього проєкту. Змінених символів: {0}', len(res['diff'])) + (_T(" (показано 60 найбільших)") if len(res['diff']) > 60 else ""))
        else:
            self.size_note.setText(_T("Це перша збірка — після наступної тут буде різниця по символах."))

    # ------------------------------ редактор ------------------------------
    def _open_diag(self, row, _col):
        it = self.diag.item(row, 1)
        if not it:
            return
        path, line, col = it.data(Qt.ItemDataRole.UserRole)
        if not path:
            return
        if not os.path.isfile(path):
            QMessageBox.information(self, _T("Файл не знайдено"), path)
            return
        cmd = m.editor_command(path, line, col)
        if cmd:
            subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _open_path(self, path):
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
