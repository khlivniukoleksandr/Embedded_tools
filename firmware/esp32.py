"""ESP32 / ESP8266: визначення чипа, прошивка кількох файлів, стирання, бекап flash, merge-bin, image-info.

esptool викликається як бібліотека (esptool.main) з власним логером — тому працює і в зібраному
PyInstaller-бінарнику, де `python -m esptool` недоступний."""
from core.i18n import _T, _TF
import glob
import json
import os
import re
import threading
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QScrollArea, QFrame, QAbstractItemView, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog,
                             QMessageBox, QProgressBar, QSizePolicy, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
                             QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import (FluentIcon as FIF, BodyLabel, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PrimaryPushButton, PushButton, TransparentToolButton)

from core.app_settings import settings
from core.ui import (Card, EmptyState, LogView, PageHeader, StatusBadge, field, human_size, kind_color, mono_font, parse_int,
                     set_secondary)
from .common import Cancelled, FirmwareJob, PortLease, PortPicker

try:
    import esptool
    from esptool.logger import TemplateLogger, log as esp_log
    ESPTOOL_VERSION = getattr(esptool, "__version__", "?")
    # У esptool >= 5.x `log` — проксі на поточний логер. Після першого set_logger() там уже наш
    # логер (обгорнутий у _LegacyLoggerAdapter), у якого немає set_logger(). Тому беремо метод
    # у стандартного логера esptool один раз, при імпорті: він змінює глобальний синглтон.
    _esp_set_logger = esp_log.set_logger
except Exception:  # pragma: no cover
    esptool = None
    TemplateLogger = object
    esp_log = None
    _esp_set_logger = None
    ESPTOOL_VERSION = None

_ESP_LOCK = threading.Lock()   # esptool має глобальний логер — одночасно лише одна операція

BOOTLOADER_OFFSET = {"esp32": 0x1000, "esp32s2": 0x1000, "esp8266": 0x0, "esp32c3": 0x0, "esp32s3": 0x0,
                     "esp32c2": 0x0, "esp32c6": 0x0, "esp32h2": 0x0, "esp32c61": 0x0, "esp32c5": 0x2000,
                     "esp32p4": 0x2000}
CHIPS = ["auto", "esp32", "esp32s2", "esp32s3", "esp32c3", "esp32c2", "esp32c5", "esp32c6", "esp32c61", "esp32h2",
         "esp32p4", "esp8266"]
FLASH_VENDORS = {0xC8: "GigaDevice", 0xEF: "Winbond", 0x20: "XMC / Micron", 0x68: "Boya", 0x5E: "Zbit",
                 0x0B: "XTX", 0x85: "Puya", 0xA1: "Fudan", 0xC2: "Macronix", 0x1C: "EON", 0x9D: "ISSI",
                 0x46: "XMC", 0xBA: "Zetta"}
INFO_KEYS = ("Chip type", "Features", "Crystal frequency", "USB mode", "MAC", "BASE MAC", "Manufacturer", "Device",
             "Detected flash size", "Flash type set in eFuse", "Flash voltage set by eFuse", "Chip ID")


class _JobLogger(TemplateLogger):
    def __init__(self, job):
        self.job = job
        self._last_pct = -1

    def print(self, *args, **kwargs):
        text = " ".join(str(a) for a in args)
        end = kwargs.get("end", "\n")
        for line in (text + ("" if end == "\n" else "")).splitlines() or [""]:
            if line.strip():
                low = line.lower()
                kind = "err" if ("error" in low or "fatal" in low) else "ok" if ("hash of data verified" in low
                                                                              or "wrote " in low) else "rx"
                self.job.log(line, kind)

    def note(self, message):
        self.job.log(f"Note: {message}", "info")

    def warning(self, message):
        self.job.log(f"Warning: {message}", "warn")

    def error(self, message):
        self.job.log(message, "err")

    def stage(self, finish=False):
        pass

    def progress_bar(self, cur_iter, total_iters, prefix="", suffix="", bar_length=30):
        if self.job.cancelled:
            raise Cancelled()
        pct = int(cur_iter * 100 / max(1, total_iters))
        if pct != self._last_pct:
            self._last_pct = pct
            self.job.progress(pct, f"{prefix.strip()} {suffix.strip()}".strip())

    def set_verbosity(self, verbosity):
        pass


def run_espefuse(job, argv):
    """espefuse (входить у пакет esptool 5.x) у поточному потоці, той самий перехоплювач логу, що й для esptool."""
    import espefuse
    return run_esptool(job, argv, main=espefuse.main, name="espefuse")


def run_esptool(job, argv, main=None, name="esptool"):
    """Виконати команду esptool у поточному (фоновому) потоці. Повертає зібраний текстовий вивід."""
    if esptool is None:
        raise RuntimeError(_T("esptool не встановлено (pip install esptool)"))
    main = main or esptool.main
    collected = []

    class Collect(_JobLogger):
        def print(self, *a, **k):
            collected.append(" ".join(str(x) for x in a))
            super().print(*a, **k)

    with _ESP_LOCK:
        lg = Collect(job)
        _esp_set_logger(lg)
        job.log(name + " " + " ".join(argv), "dim")
        try:
            main(list(argv))
        except SystemExit as e:
            if e.code not in (0, None):
                raise RuntimeError(_TF('{0} завершився з кодом {1}', name, e.code))
        except Cancelled:
            raise
        except Exception as e:
            msg = str(e).strip()
            if "Failed to connect" in msg or "No serial data received" in msg:
                msg += (_T("\n\nПідказки: утримуйте BOOT і натисніть RESET (EN); спробуйте нижчу швидкість; "
                        "перевірте кабель (не лише живлення) і драйвер CP210x/CH340."))
            raise RuntimeError(msg) from None
    return "\n".join(collected)


def parse_info(text):
    info = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z][A-Za-z ]+?):\s+(.+)$", line)
        if m and m.group(1).strip() in INFO_KEYS:
            info.setdefault(m.group(1).strip(), m.group(2).strip())
        m = re.match(r"^Connected to (\S+) on", line)
        if m:
            info["chip_name"] = m.group(1)
    if "Manufacturer" in info:
        try:
            info["Manufacturer"] += f" ({FLASH_VENDORS.get(int(info['Manufacturer'], 16), '?')})"
        except ValueError:
            pass
    return info


def chip_key(chip_name):
    """'ESP32-S3' → 'esp32s3'."""
    return (chip_name or "").lower().replace("-", "").replace(" ", "")


def guess_offset(path, chip="esp32"):
    n = os.path.basename(path).lower()
    if "merged" in n or "factory" in n or "full" in n:
        return 0x0
    if "bootloader" in n:
        return BOOTLOADER_OFFSET.get(chip, 0x1000)
    if "partition" in n:
        return 0x8000
    if "boot_app0" in n or "ota_data" in n:
        return 0xE000
    if "spiffs" in n or "littlefs" in n or "fatfs" in n:
        return None
    return 0x10000


def import_build_dir(path, chip="esp32"):
    """Знайти, що прошивати, у папці збірки. → (rows, settings, chip) або (None, None, None)."""
    cands = [os.path.join(path, "flasher_args.json"), os.path.join(path, "build", "flasher_args.json")]
    for fa in cands:
        if os.path.isfile(fa):
            with open(fa, encoding="utf-8") as f:
                j = json.load(f)
            base = os.path.dirname(fa)
            rows = [(int(off, 0), os.path.join(base, rel)) for off, rel in j.get("flash_files", {}).items()]
            rows.sort()
            fs = j.get("flash_settings", {})
            ch = (j.get("extra_esptool_args") or {}).get("chip")
            return rows, fs, ch
    # PlatformIO: .pio/build/<env>/ або сама папка env
    envs = [path] + sorted(glob.glob(os.path.join(path, ".pio", "build", "*")))
    for env in envs:
        fw = os.path.join(env, "firmware.bin")
        if os.path.isfile(fw):
            rows = []
            bl = os.path.join(env, "bootloader.bin")
            if os.path.isfile(bl):
                rows.append((BOOTLOADER_OFFSET.get(chip, 0x1000), bl))
            pt = os.path.join(env, "partitions.bin")
            if os.path.isfile(pt):
                rows.append((0x8000, pt))
            rows.append((0x10000, fw))
            return rows, {}, None
    # Arduino IDE (Sketch → Export compiled binary)
    merged = glob.glob(os.path.join(path, "**", "*.merged.bin"), recursive=True)
    if merged:
        return [(0x0, merged[0])], {}, None
    apps = [p for p in glob.glob(os.path.join(path, "**", "*.ino.bin"), recursive=True)]
    if apps:
        app = apps[0]
        stem = app[:-len(".bin")]
        rows = []
        if os.path.isfile(stem + ".bootloader.bin"):
            rows.append((BOOTLOADER_OFFSET.get(chip, 0x1000), stem + ".bootloader.bin"))
        if os.path.isfile(stem + ".partitions.bin"):
            rows.append((0x8000, stem + ".partitions.bin"))
        rows.append((0x10000, app))
        return rows, {}, None
    return None, None, None


class Esp32Page(QWidget):
    open_monitor = pyqtSignal(str, int)     # порт, швидкість
    open_designer = pyqtSignal()
    notify = pyqtSignal(str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.job = None
        self._lease = None
        self.detected_chip = None
        self.setAcceptDrops(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        hdr = PageHeader("⚡", "ESP32 / ESP8266",
                         _T("Визначення чипа, прошивка, стирання, бекап flash. esptool ")
                         + (ESPTOOL_VERSION or _T("не встановлено")))
        self.chip_state = StatusBadge(_T("Чип не визначено"), "neutral")
        b_design = PushButton(FIF.LAYOUT, _T("Конструктор плат"))
        b_design.setToolTip(_T("Проєкт підключень: розпіновка плати, датчики, дроти, pins.h"))
        b_design.clicked.connect(self.open_designer)
        hdr.right.addWidget(self.chip_state, 0, Qt.AlignmentFlag.AlignVCenter)
        hdr.right.addWidget(b_design, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hdr)

        # ---------------- підключення ----------------
        conn = Card()
        r = QHBoxLayout()
        r.setSpacing(8)
        self.port = PortPicker("esp")
        r.addLayout(field(_T("Порт"), self.port), 3)
        self.chip_combo = ComboBox()
        self.chip_combo.addItems(CHIPS)
        r.addLayout(field(_T("Чип"), self.chip_combo))
        self.baud = EditableComboBox()
        self.baud.addItems(["115200", "230400", "460800", "921600", "1500000", "2000000"])
        self.baud.setText(str(settings.get("esp_baud")))
        r.addLayout(field(_T("Швидкість прошивки"), self.baud))
        self.before = ComboBox()
        for k, v in (("default-reset", _T("Авто (DTR/RTS)")), ("usb-reset", "USB-JTAG reset"), ("no-reset", _T("Без reset (BOOT вручну)"))):
            self.before.addItem(v, userData=k)
        r.addLayout(field(_T("Вхід у загрузчик"), self.before))
        self.after = ComboBox()
        for k, v in (("hard-reset", _T("Перезапуск")), ("no-reset", _T("Без перезапуску")), ("soft-reset", "Soft reset")):
            self.after.addItem(v, userData=k)
        self.after.setCurrentIndex(["hard-reset", "no-reset", "soft-reset"].index(settings.get("esp_after") or "hard-reset"))
        r.addLayout(field(_T("Після"), self.after))
        self.btn_detect = PrimaryPushButton(FIF.SEARCH, _T("Визначити чип"))
        self.btn_detect.clicked.connect(self.detect)
        r.addLayout(field(" ", self.btn_detect))
        conn.body.addLayout(r)
        root.addWidget(conn)

        # вкладки: прошивка + інструменти flash (розділи, NVS, eFuse, core dump); лог спільний — під вкладками
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        flash_tab = QWidget()
        split = QHBoxLayout(flash_tab)
        split.setContentsMargins(0, 10, 0, 0)
        split.setSpacing(10)
        # ---------------- ліва колонка: інформація + дії ----------------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(10)
        info = Card(_T("Інформація про чип"))
        self.info_grid = QGridLayout()
        self.info_grid.setColumnStretch(1, 1)
        self.info_grid.setHorizontalSpacing(12)
        self.info_grid.setVerticalSpacing(4)
        self.info_labels = {}
        for i, (k, title) in enumerate((("Chip type", _T("Чип")), ("Features", _T("Можливості")), ("Crystal frequency", _T("Кварц")),
                                        ("MAC", "MAC"), ("USB mode", "USB"), ("Manufacturer", _T("Flash виробник")),
                                        ("Device", "Flash ID"), ("Detected flash size", _T("Обсяг flash")))):
            a = set_secondary(CaptionLabel(title))
            b = BodyLabel("—")
            b.setWordWrap(True)
            b.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.info_grid.addWidget(a, i, 0, Qt.AlignmentFlag.AlignTop)
            self.info_grid.addWidget(b, i, 1)
            self.info_labels[k] = b
        info.body.addLayout(self.info_grid)
        ll.addWidget(info)

        acts = Card(_T("Інші дії"))
        g = QGridLayout()
        g.setSpacing(6)
        items = [(FIF.ERASE_TOOL, _T("Стерти всю flash"), self.erase_all),
                 (FIF.SAVE, _T("Бекап flash → файл"), self.read_flash),
                 (FIF.TAG, _T("Прочитати MAC"), lambda: self._simple("read-mac")),
                 (FIF.VPN, "Security info", lambda: self._simple("get-security-info")),
                 (FIF.INFO, _T("Інфо про .bin"), self.image_info),
                 (FIF.TILES, _T("Об'єднати в один .bin"), self.merge_bin),
                 (FIF.UPDATE, _T("Перезапустити плату"), lambda: self._simple("run"))]
        self.action_buttons = []
        for i, (ic, t, fn) in enumerate(items):
            b = PushButton(ic, t)
            b.clicked.connect(fn)
            g.addWidget(b, i // 2, i % 2)
            self.action_buttons.append(b)
        acts.body.addLayout(g)
        ll.addWidget(acts)
        ll.addStretch(1)
        _sc = QScrollArea()
        _sc.setWidgetResizable(True)
        _sc.setFrameShape(QFrame.Shape.NoFrame)
        _sc.setWidget(left)
        _sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        _sc.setMinimumWidth(max(360, left.sizeHint().width() + 16))   # кнопки «Інших дій» не обрізаються
        _sc.setMaximumWidth(460)
        split.addWidget(_sc)

        # ---------------- права колонка: файли + прошивка ----------------
        files = Card(_T("Що прошивати"))
        bar = QHBoxLayout()
        bar.setSpacing(6)
        b_add = PushButton(FIF.ADD, _T("Файли…"))
        b_add.clicked.connect(self.add_files)
        b_imp = PushButton(FIF.FOLDER, _T("Імпорт папки збірки…"))
        b_imp.clicked.connect(self.import_dir)
        b_rm = TransparentToolButton(FIF.DELETE)
        b_rm.setToolTip(_T("Прибрати вибрані файли"))
        b_rm.clicked.connect(self.remove_selected)
        for b in (b_add, b_imp):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(b_rm)
        files.head.addLayout(bar)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["✓", _T("Адреса"), _T("Файл"), _T("Розмір")])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 36)
        self.table.setColumnWidth(1, 110)
        self.table.setColumnWidth(3, 90)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setFont(mono_font(10))
        self.table.setMinimumHeight(110)
        self.table.itemChanged.connect(lambda *_: self._save_rows())
        # порожній список файлів → підказка, куди перетягувати
        self.files_empty = EmptyState(FIF.FOLDER, _T("Файли не додано"),
                                      _T("Перетягніть сюди .bin або папку збірки (ESP-IDF, PlatformIO, Arduino) — "
                                         "адреси підставляться автоматично."))
        self.files_empty.layout().setContentsMargins(8, 4, 8, 4)
        self.files_stack = QStackedWidget()
        self.files_stack.addWidget(self.files_empty)
        self.files_stack.addWidget(self.table)
        self.files_stack.setMinimumHeight(120)
        for sig in (self.table.model().rowsInserted, self.table.model().rowsRemoved, self.table.model().modelReset):
            sig.connect(self._sync_files_empty)
        files.body.addWidget(self.files_stack, 1)
        opts = QHBoxLayout()
        opts.setSpacing(8)
        self.fmode = ComboBox()
        self.fmode.addItems(["keep", "qio", "qout", "dio", "dout"])
        self.fmode.setCurrentText(settings.get("esp_flash_mode") or "keep")
        opts.addLayout(field("Flash mode", self.fmode))
        self.ffreq = ComboBox()
        self.ffreq.addItems(["keep", "80m", "60m", "48m", "40m", "26m", "20m"])
        opts.addLayout(field("Flash freq", self.ffreq))
        self.fsize = ComboBox()
        self.fsize.addItems(["keep", "detect", "1MB", "2MB", "4MB", "8MB", "16MB", "32MB"])
        opts.addLayout(field("Flash size", self.fsize))
        self.mon_baud = EditableComboBox()
        self.mon_baud.addItems(["115200", "74880", "921600", "9600"])
        self.mon_baud.setText("115200")
        self.mon_baud.setFixedWidth(120)
        opts.addLayout(field(_T("Монітор, бод"), self.mon_baud))
        opts.addStretch(1)
        files.body.addLayout(opts)
        chks = QHBoxLayout()
        chks.setSpacing(16)
        self.chk_erase = CheckBox(_T("Стерти всю flash перед записом"))
        self.chk_monitor = CheckBox(_T("Відкрити Serial-монітор після прошивки"))
        self.chk_monitor.setChecked(bool(settings.get("esp_open_monitor")))
        self.chk_monitor.toggled.connect(lambda v: settings.put(esp_open_monitor=v))
        chks.addWidget(self.chk_erase)
        chks.addWidget(self.chk_monitor)
        chks.addStretch(1)
        files.body.addLayout(chks)
        fl = QHBoxLayout()
        fl.setSpacing(8)
        self.btn_flash = PrimaryPushButton(FIF.SEND, _T("Прошити"))
        self.btn_flash.setMinimumHeight(34)
        self.btn_flash.clicked.connect(self.flash)
        fl.addWidget(self.btn_flash, 1)
        self.btn_cancel = PushButton(FIF.CLOSE, _T("Скасувати"))
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel)
        fl.addWidget(self.btn_cancel)
        files.body.addLayout(fl)
        pr = QHBoxLayout()
        pr.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        self.progress.setFormat("%p%")
        pr.addWidget(self.progress, 1)
        self.job_state = StatusBadge(_T("Очікування"), "neutral")
        pr.addWidget(self.job_state)
        files.body.addLayout(pr)
        split.addWidget(files, 1)
        self.tabs.addTab(flash_tab, _T("Прошивка"))

        from .esp_tools import EspToolsPanel
        self.tools_panel = EspToolsPanel(self, self.tabs)

        vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.setChildrenCollapsible(False)
        vsplit.addWidget(self.tabs)
        self.log = LogView()
        self.log.setPlaceholderText(_T("Тут з'явиться вивід esptool: визначення чипа, прошивка, стирання…"))
        self.log.setMinimumHeight(64)
        vsplit.addWidget(self.log)
        vsplit.setStretchFactor(0, 1)
        vsplit.setSizes([600, 96])
        # бажана висота тіла не роздуває сторінку (інакше на 1366×768 з'являється прокрутка) — лише мінімум
        vsplit.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        vsplit.setMinimumHeight(vsplit.minimumSizeHint().height())
        root.addWidget(vsplit, 1)
        self._sync_files_empty()

        for row in settings.get("esp_rows") or []:
            if os.path.isfile(row.get("path", "")):
                self._add_row(row.get("offset", 0x10000), row["path"], row.get("on", True), save=False)
        if esptool is None:
            self.log.log(_T("esptool не знайдено — встановіть: pip install esptool"), "err")

    # ------------------------------ файли ------------------------------
    def _sync_files_empty(self, *_):
        self.files_stack.setCurrentWidget(self.table if self.table.rowCount() else self.files_empty)

    def _chip(self):
        c = self.chip_combo.currentText()
        if c == "auto":
            return chip_key(self.detected_chip) or "esp32"
        return c

    def _add_row(self, offset, path, on=True, save=True):
        self.table.blockSignals(True)
        r = self.table.rowCount()
        self.table.insertRow(r)
        chk = QTableWidgetItem()
        chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        chk.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.table.setItem(r, 0, chk)
        self.table.setItem(r, 1, QTableWidgetItem("0x%X" % offset if offset is not None else "0x?"))
        it = QTableWidgetItem(path)
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
        it.setToolTip(path)
        self.table.setItem(r, 2, it)
        size = os.path.getsize(path) if os.path.isfile(path) else 0
        s = QTableWidgetItem(human_size(size))
        s.setFlags(s.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(r, 3, s)
        self.table.blockSignals(False)
        if save:
            self._save_rows()

    def rows(self):
        out = []
        for r in range(self.table.rowCount()):
            on = self.table.item(r, 0).checkState() == Qt.CheckState.Checked
            off = parse_int(self.table.item(r, 1).text())
            out.append((on, off, self.table.item(r, 2).text()))
        return out

    def _save_rows(self):
        settings.put(esp_rows=[{"on": on, "offset": off if off is not None else 0x10000, "path": p}
                               for on, off, p in self.rows()])

    def add_files(self, paths=None):
        if not paths:
            paths, _ = QFileDialog.getOpenFileNames(self, _T("Файли прошивки"), "", _T("Бінарники (*.bin);;Усі (*)"))
        for p in paths:
            off = guess_offset(p, self._chip())
            if off is None:
                off, ok = QInputDialog.getText(self, _T("Адреса"), _TF('Адреса для {0} (напр. 0x290000):', os.path.basename(p)))
                off = parse_int(off) if ok else None
                if off is None:
                    continue
            self._add_row(off, p)

    def import_dir(self, path=None):
        if not path:
            path = QFileDialog.getExistingDirectory(self, _T("Папка збірки (build/, .pio/build/<env>, export)"))
        if not path:
            return
        rows, fs, chip = import_build_dir(path, self._chip())
        if not rows:
            QMessageBox.information(self, _T("Імпорт"), _T("Не знайдено flasher_args.json, firmware.bin чи *.ino.bin."))
            return
        self.table.setRowCount(0)
        for off, p in rows:
            self._add_row(off, p, save=False)
        self._save_rows()
        if fs:
            for combo, key in ((self.fmode, "flash_mode"), (self.ffreq, "flash_freq"), (self.fsize, "flash_size")):
                v = fs.get(key)
                if v and combo.findText(v) >= 0:
                    combo.setCurrentText(v)
        if chip and chip in CHIPS:
            self.chip_combo.setCurrentText(chip)
        self.log.log(_TF('Імпортовано {0} файл(и) з {1}', len(rows), path) + (_TF(' (чип {0})', chip) if chip else ""), "ok")

    def remove_selected(self):
        for r in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(r)
        self._save_rows()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        dirs = [p for p in paths if os.path.isdir(p)]
        if dirs:
            self.import_dir(dirs[0])
        files = [p for p in paths if os.path.isfile(p)]
        if files:
            self.add_files(files)

    # ------------------------------ запуск ------------------------------
    def _base_args(self, port):
        chip = self.chip_combo.currentText()
        return ["--chip", chip, "-p", port, "-b", self.baud.text().strip() or "460800",
                "--before", self.before.currentData(), "--after", self.after.currentData()]

    def _start(self, title, fn, port, on_ok=None):
        if self.job:
            return
        if not port:
            QMessageBox.warning(self, "ESP32", _T("Оберіть порт."))
            return
        settings.put(esp_baud=parse_int(self.baud.text(), 460800), esp_after=self.after.currentData())
        self._lease = PortLease(port).__enter__()
        if self._lease.owner:
            self.log.log(_TF('Порт {0} звільнено ({1}) — поверну після операції', port, self._lease.owner), "warn")
        self.job = FirmwareJob(fn, title)
        self.job.line.connect(self.log.log)
        self.job.progress_changed.connect(self._on_progress)
        self.job.finished_ok.connect(lambda res: self._done(True, res, on_ok))
        self.job.failed.connect(lambda msg: self._done(False, msg, None))
        self._busy(True)
        self.job_state.set(title + "…", "accent")
        self.log.log(f"▶ {title}", "sys")
        self.progress.setValue(0)
        self._t0 = time.time()
        self.job.start()

    def _on_progress(self, pct, label):
        if pct < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)
        self.progress.setFormat(f"%p%  {label}" if label else "%p%")

    def _busy(self, on):
        for w in [self.btn_flash, self.btn_detect] + self.action_buttons:
            w.setEnabled(not on)
        self.btn_cancel.setEnabled(on)

    def _done(self, ok, res, on_ok):
        job = self.job
        if job:
            job.wait(2000)
        self.job = None
        self._busy(False)
        self.progress.setRange(0, 100)
        dt = time.time() - getattr(self, "_t0", time.time())
        if ok:
            self.progress.setValue(100)
            self.progress.setFormat(_T("готово"))
            self.job_state.set(_T("Готово"), "success")
            self.log.log(_TF('✔ Готово за {0:.1f} с', dt), "ok")
            if on_ok:
                try:
                    on_ok(res)
                except Exception as e:
                    self.log.log(f"{e}", "err")
        else:
            self.progress.setFormat(_T("помилка"))
            self.job_state.set(_T("Помилка"), "danger")
            self.log.log(f"✖ {res}", "err")
        if self._lease:
            lease, self._lease = self._lease, None
            lease.__exit__(None, None, None)

    def cancel(self):
        if self.job and QMessageBox.question(
                self, _T("Скасувати"), _T("Перервати операцію? Якщо йде запис — прошивка буде неповною.")) \
                == QMessageBox.StandardButton.Yes:
            self.job.cancel()

    # ------------------------------ команди ------------------------------
    def detect(self):
        port = self.port.port()
        args = self._base_args(port) + ["flash-id"]

        def work(job):
            return parse_info(run_esptool(job, args))
        self._start(_T("Визначення чипа"), work, port, on_ok=self._show_info)

    def _show_info(self, info):
        for k, lbl in self.info_labels.items():
            lbl.setText(info.get(k, "—"))
        name = info.get("chip_name") or info.get("Chip type", "")
        self.detected_chip = name
        if name:
            self.chip_state.set(info.get('Chip type', name), "ok")
            self.notify.emit(_T("ESP визначено"), f"{info.get('Chip type', name)} · flash {info.get('Detected flash size', '?')}", "info")

    def _simple(self, cmd):
        port = self.port.port()
        args = self._base_args(port) + [cmd]
        self._start(cmd, lambda job: run_esptool(job, args), port)

    def erase_all(self):
        if QMessageBox.question(self, _T("Стерти flash"), _T("Стерти ВСЮ flash-пам'ять (включно з NVS / Wi-Fi налаштуваннями)?")) \
                != QMessageBox.StandardButton.Yes:
            return
        port = self.port.port()
        args = self._base_args(port) + ["erase-flash"]
        self._start(_T("Стирання flash"), lambda job: run_esptool(job, args), port)

    def read_flash(self):
        size, ok = QInputDialog.getText(self, _T("Бекап flash"), _T("Скільки зчитати (напр. 4M, 0x400000 або ALL):"), text="ALL")
        if not ok:
            return
        size = size.strip().upper() or "ALL"
        if size != "ALL":
            n = parse_int(size)
            if not n:
                QMessageBox.warning(self, _T("Бекап"), _T("Некоректний розмір."))
                return
            size = hex(n)
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти бекап"), time.strftime("esp_flash_%Y%m%d_%H%M.bin"), "*.bin")
        if not path:
            return
        port = self.port.port()
        args = self._base_args(port) + ["read-flash", "0", size, path]
        self._start(_T("Зчитування flash"), lambda job: run_esptool(job, args), port,
                    on_ok=lambda _: self.log.log(_TF('Збережено: {0} ({1})', path, human_size(os.path.getsize(path))), "ok"))

    def image_info(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Образ ESP"), "", "*.bin")
        if not path:
            return
        args = ["image-info", path]

        def work(job):
            return run_esptool(job, args)
        if self.job:
            return
        self._t0 = time.time()
        self.job = FirmwareJob(work, "image-info")
        self.job.line.connect(self.log.log)
        self.job.finished_ok.connect(lambda r: self._done(True, r, None))
        self.job.failed.connect(lambda m: self._done(False, m, None))
        self._busy(True)
        self.job.start()

    def merge_bin(self):
        rows = [(off, p) for on, off, p in self.rows() if on]
        if not rows:
            QMessageBox.information(self, "Merge", _T("Додайте файли в таблицю."))
            return
        out, _ = QFileDialog.getSaveFileName(self, _T("Об'єднаний образ (прошивати з 0x0)"), "merged.bin", "*.bin")
        if not out:
            return
        chip = self._chip()
        args = ["--chip", chip, "merge-bin", "-o", out]
        for combo, flag in ((self.fmode, "--flash-mode"), (self.ffreq, "--flash-freq"), (self.fsize, "--flash-size")):
            if combo.currentText() not in ("keep", "detect"):
                args += [flag, combo.currentText()]
        for off, p in rows:
            args += [hex(off), p]
        if self.job:
            return
        self._t0 = time.time()
        self.job = FirmwareJob(lambda job: run_esptool(job, args), "merge-bin")
        self.job.line.connect(self.log.log)
        self.job.finished_ok.connect(lambda r: self._done(True, r, lambda _: self.log.log(_TF('Створено {0}', out), "ok")))
        self.job.failed.connect(lambda m: self._done(False, m, None))
        self._busy(True)
        self.job.start()

    def flash(self):
        rows = [(off, p) for on, off, p in self.rows() if on]
        if not rows:
            QMessageBox.information(self, _T("Прошивка"), _T("Додайте хоча б один файл."))
            return
        problems = []
        for off, p in rows:
            if off is None:
                problems.append(_TF('{0}: некоректна адреса', os.path.basename(p)))
            elif not os.path.isfile(p):
                problems.append(_TF('{0}: файл не знайдено', p))
            elif off % 0x1000:
                problems.append(_TF('{0}: адреса 0x{1:X} не вирівняна на 4 КБ (0x1000)', os.path.basename(p), off))
        spans = sorted((off, off + os.path.getsize(p), os.path.basename(p)) for off, p in rows
                       if off is not None and os.path.isfile(p))
        for a, b in zip(spans, spans[1:]):
            if b[0] < a[1]:
                problems.append(_TF('{0} (до 0x{1:X}) перекривається з {2} (з 0x{3:X})', a[2], a[1], b[2], b[0]))
        if problems:
            QMessageBox.warning(self, _T("Перевірка"), "\n".join(problems))
            return
        port = self.port.port()
        args = self._base_args(port) + ["write-flash"]
        if self.chk_erase.isChecked():
            args.append("--erase-all")
        for combo, flag in ((self.fmode, "--flash-mode"), (self.ffreq, "--flash-freq"), (self.fsize, "--flash-size")):
            if combo.currentText() != "keep":
                args += [flag, combo.currentText()]
        settings.put(esp_flash_mode=self.fmode.currentText())
        for off, p in rows:
            args += [hex(off), p]
        total = sum(os.path.getsize(p) for _, p in rows)
        self.log.log(_TF('Файлів: {0}, разом {1}', len(rows), human_size(total)), "info")
        self._flash_port = port
        self._start(_T("Прошивка"), lambda job: run_esptool(job, args), port, on_ok=self._after_flash)

    def _after_flash(self, _res):
        self.chip_state.set(_T("Прошито"), "ok")
        self.notify.emit(_T("ESP32 прошито"), _TF('{0}: прошивку записано', self._flash_port), "online")
        if self.chk_monitor.isChecked() and self.after.currentData() != "no-reset":
            port = self._flash_port
            baud = parse_int(self.mon_baud.text(), 115200)
            QTimer.singleShot(600, lambda: self.open_monitor.emit(port, baud))

    def busy(self):
        return self.job is not None

    def shutdown(self):
        if self.job:
            self.job.cancel()
            self.job.wait(3000)
