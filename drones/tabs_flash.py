"""Вкладка «Прошивка»: ArduPilot / PX4 через USB-завантажувач, з підбором прошивки з каталогу ArduPilot."""
from core.i18n import _T, _TF
import os

from PyQt6.QtCore import QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QProgressBar, QSpinBox,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QFileDialog, QAbstractItemView)
from qfluentwidgets import ComboBox, PrimaryPushButton, PushButton, ToolButton
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.ui import Card, LogView
from . import flasher


class _Task(QThread):
    done = pyqtSignal(object, str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn(), "")
        except Exception as e:
            self.done.emit(None, f"{type(e).__name__}: {e}")


class FlashTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.fw = None
        self.worker = None
        self._task = None
        self._manifest = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        top = QHBoxLayout()
        # ---------------- файл і плата
        c = Card(_T("Прошивка польотника ArduPilot / PX4"),
                 _T("Через USB-завантажувач (як у Mission Planner / QGC). Betaflight / INAV прошиваються в DFU — "
                    "розділ «Прошивка» → STM32."))
        r = QHBoxLayout()
        b = PushButton(FIF.FOLDER, _T("Файл .apj / .px4…"))
        b.clicked.connect(self._pick)
        r.addWidget(b)
        b = PushButton(FIF.SEARCH, _T("Визначити плату"))
        b.setToolTip(_T("Знайти завантажувач і прочитати board_id та обсяг flash, нічого не змінюючи"))
        b.clicked.connect(self._identify)
        self.b_ident = b
        r.addWidget(b)
        r.addStretch(1)
        c.body.addLayout(r)
        self.fw_info = QLabel(_T("Прошивку не вибрано"))
        self.fw_info.setWordWrap(True)
        c.body.addWidget(self.fw_info)
        r = QHBoxLayout()
        r.addWidget(QLabel(_T("Порт")))
        self.port = ComboBox()
        self.port.setMinimumWidth(200)
        r.addWidget(self.port)
        b = ToolButton(FIF.SYNC)
        b.setToolTip(_T("Оновити список портів"))
        b.clicked.connect(self._fill_ports)
        r.addWidget(b)
        r.addStretch(1)
        c.body.addLayout(r)
        self.reboot = QCheckBox(_T("Спершу перезапустити підключений MAVLink-апарат у завантажувач"))
        self.reboot.setChecked(True)
        c.body.addWidget(self.reboot)
        self.force = QCheckBox(_T("Ігнорувати невідповідність board_id (небезпечно)"))
        c.body.addWidget(self.force)
        r = QHBoxLayout()
        self.b_flash = PrimaryPushButton(FIF.SPEED_HIGH, _T("Прошити"))
        self.b_flash.clicked.connect(self._flash)
        r.addWidget(self.b_flash)
        self.b_cancel = PushButton(_T("Скасувати"))
        self.b_cancel.setEnabled(False)
        self.b_cancel.clicked.connect(lambda: self.worker and self.worker.cancel())
        r.addWidget(self.b_cancel)
        self.prog = QProgressBar()
        r.addWidget(self.prog, 1)
        c.body.addLayout(r)
        top.addWidget(c, 1)
        # ---------------- каталог
        c2 = Card(_T("Каталог ArduPilot"), _T("firmware.ardupilot.org — офіційні релізи для board_id плати"))
        r = QHBoxLayout()
        r.addWidget(QLabel("board_id"))
        self.board = QSpinBox()
        self.board.setRange(0, 100000)
        self.board.setValue(int(settings.get("drone_board_id") or 140))
        r.addWidget(self.board)
        self.vehicle = ComboBox()
        for v in ("Copter", "Plane", "Rover", "Sub", "AntennaTracker", "Blimp", "AP_Periph"):
            self.vehicle.addItem(v)
        r.addWidget(self.vehicle)
        b = PushButton(FIF.GLOBE, _T("Знайти"))
        b.setToolTip(_T("Завантажити каталог прошивок ArduPilot (≈ 5 МБ, кешується до перезапуску)"))
        b.clicked.connect(self._search)
        self.b_search = b
        r.addWidget(b)
        c2.body.addLayout(r)
        self.cat = QTableWidget(0, 3)
        self.cat.setHorizontalHeaderLabels([_T("Тип"), _T("Версія"), _T("Платформа")])
        self.cat.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.cat.verticalHeader().setVisible(False)
        self.cat.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cat.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cat.cellDoubleClicked.connect(lambda *_: self._fetch())
        c2.body.addWidget(self.cat, 1)
        b = PushButton(FIF.DOWNLOAD, _T("Завантажити вибрану"))
        b.clicked.connect(self._fetch)
        c2.body.addWidget(b)
        top.addWidget(c2, 1)
        lay.addLayout(top, 1)
        self.log = LogView()
        lay.addWidget(self.log, 1)
        self._entries = []
        self._fill_ports()

    # ------------------------------ файл ------------------------------
    def _fill_ports(self):
        self.port.clear()
        self.port.addItem(_T("Авто (знайти завантажувач)"), userData=None)
        try:
            from serial_tools.ports import list_serial_ports
            for p in list_serial_ports(include_virtual=False):
                self.port.addItem(f"{p.device}  {p.description}".strip(), userData=p.device)
        except Exception:
            pass

    def _pick(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Прошивка"), settings.get("drone_fw_dir") or "",
                                              _T("Прошивка ArduPilot / PX4 (*.apj *.px4);;Усі (*)"))
        if path:
            settings.put(drone_fw_dir=os.path.dirname(path))
            self.load(path)

    def load(self, path):
        try:
            fw = flasher.load_firmware(path)
        except (OSError, flasher.FlashError) as e:
            self.fw = None
            self.fw_info.setText(_TF("✗ {0}", e))
            return False
        self.fw = fw
        desc = fw.get("description") or fw.get("summary") or ""
        ver = " ".join(str(fw[k]) for k in ("version", "git_identity") if fw.get(k))
        self.fw_info.setText(_TF("<b>{0}</b><br>board_id {1} {2} · {3} КБ · {4} {5}", os.path.basename(path),
                                 fw["board_id"], fw["board_name"], fw["image_size"] // 1024, desc, ver))
        self.board.setValue(fw["board_id"])
        self.log.log(_TF("Прошивка: {0}", path), "dim")
        return True

    # ------------------------------ прошивка ------------------------------
    def _busy(self, on):
        self.b_flash.setEnabled(not on)
        self.b_ident.setEnabled(not on)
        self.b_cancel.setEnabled(on)

    def _enter_bootloader(self):
        """Апарат підключено по MAVLink → MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN(3) і закрити порт, щоб звільнити USB."""
        if not (self.reboot.isChecked() and self.page.proto == "mavlink" and self.page.mav.vehicle()
                and self.page.link.is_open()):
            return 0
        self.log.log(_T("Перезапускаю апарат у завантажувач…"), "warn")
        self.page.mav.command("reboot", param1=3)
        QTimer.singleShot(400, self.page.disconnect_link)
        return 900

    def _start(self, fw):
        delay = self._enter_bootloader()
        self._busy(True)
        self.prog.setValue(0)
        self.worker = flasher.FlashWorker(fw, self.port.currentData(), self.force.isChecked())
        self.worker.log.connect(lambda t: self.log.log(t, "rx"))
        self.worker.progress.connect(lambda a, b: (self.prog.setMaximum(max(1, b)), self.prog.setValue(a)))
        self.worker.identified.connect(lambda info: self.board.setValue(info["board_id"]))
        self.worker.done.connect(self._done)
        QTimer.singleShot(delay, self.worker.start)

    def _identify(self):
        self._start(None)

    def _flash(self):
        if self.fw is None:
            self.page.notify.emit(_T("Прошивка"), _T("Спершу виберіть файл прошивки або завантажте з каталогу"), "warn")
            return
        if QMessageBox.question(self, _T("Прошивка"), _TF(
                "Прошити польотник (board_id {0}, {1} КБ)? Не від'єднуйте USB до завершення. Параметри зберігаються, "
                "але після зміни типу апарата (Copter → Plane) налаштуйте їх заново.",
                self.fw["board_id"], self.fw["image_size"] // 1024)) != QMessageBox.StandardButton.Yes:
            return
        self._start(self.fw)

    def _done(self, ok, text):
        self._busy(False)
        self.worker = None
        self.log.log(("✓ " if ok else "✗ ") + text, "ok" if ok else "err")
        self.page.notify.emit(_T("Прошивка"), text, "ok" if ok else "err")

    def busy(self):
        return self.worker is not None

    # ------------------------------ каталог ------------------------------
    def _search(self):
        settings.put(drone_board_id=self.board.value())
        if self._manifest is not None:
            self._show()
            return
        self.b_search.setEnabled(False)
        self.log.log(_T("Завантажую каталог прошивок ArduPilot…"), "dim")
        self._task = _Task(flasher.fetch_manifest)
        self._task.done.connect(self._manifest_done)
        self._task.start()

    def _manifest_done(self, m, err):
        self.b_search.setEnabled(True)
        self._task = None
        if err:
            self.log.log(_TF("✗ Каталог: {0}", err), "err")
            return
        self._manifest = m
        self._show()

    def _show(self):
        veh = self.vehicle.currentText()
        self._entries = [e for e in flasher.manifest_for_board(self._manifest, self.board.value())
                         if e["vehicle"] == veh]
        self.cat.setRowCount(len(self._entries))
        for i, e in enumerate(self._entries):
            for c, v in enumerate((e["vehicle"], e["version"], e["platform"])):
                self.cat.setItem(i, c, QTableWidgetItem(v))
        if self._entries:
            self.cat.selectRow(0)
        self.log.log(_TF("Знайдено прошивок: {0} (board_id {1}, {2})", len(self._entries), self.board.value(), veh)
                     if self._entries else _TF("Для board_id {0} ({1}) офіційних прошивок немає", self.board.value(), veh),
                     "ok" if self._entries else "warn")

    def _fetch(self):
        row = self.cat.currentRow()
        if not 0 <= row < len(self._entries):
            return
        e = self._entries[row]
        from core.app_paths import data_dir
        dest = os.path.join(data_dir(), "firmware", f"{e['platform']}-{e['vehicle']}-{e['version']}")
        self.log.log(_TF("Завантажую {0}…", e["url"]), "dim")
        self._task = _Task(lambda: flasher.download(e["url"], dest))
        self._task.done.connect(lambda path, err: self.log.log(_TF("✗ {0}", err), "err") if err else self.load(path))
        self._task.start()
