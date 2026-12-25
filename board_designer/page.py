"""Сторінка «Конструктор плат»: проєкти, полотно зі схемою підключень, бібліотека, властивості, розпіновка, перевірка."""
from core.i18n import _T, _TF
import csv
import glob
import json
import os
import re
import time
import uuid

from PyQt6.QtCore import QMimeData, QPoint, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDrag, QImage, QKeySequence, QPageLayout, QPageSize, QPainter, QPdfWriter, QShortcut
from PyQt6.QtWidgets import (QAbstractItemView, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                             QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QListWidget,
                             QProgressBar, QSpinBox, QFrame, QScrollArea, QSizePolicy, QStackedWidget,
                             QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QSplitter, QTableWidget,
                             QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, EditableComboBox, LineEdit,
                            PrimaryPushButton, PushButton, SearchLineEdit, StrongBodyLabel, ToolButton,
                            TransparentPushButton, TransparentToolButton, FluentIcon as FIF, InfoBarIcon)

from core.app_paths import data_file
from core.app_settings import settings
from core.theme import FONT_PX, RADIUS, SPACE, color
from core.ui import PageHeader, StatusBadge, copy_text, kind_color, mono_font, set_font_px, set_secondary, theme_changed
from . import export, library, model, power
from .canvas import BoardScene, BoardView, ComponentItem, NoteItem, WireItem, canvas_color
from .dialogs import CodeDialog, TargetDialog
from .guide import EmptyState, HelpDialog, SidePanel, Tour, build_example

KINDS = ["io", "in", "out", "analog", "power", "gnd", "ctrl", "passive", "nc"]
KIND_UA = {"io": _T("вхід/вихід"), "in": _T("вхід"), "out": _T("вихід"), "analog": _T("аналоговий"), "power": _T("живлення"), "gnd": _T("земля"),
           "ctrl": _T("керування (RST/EN)"), "passive": _T("пасивний"), "nc": _T("не підключено")}
ROLES = ["", "i2c_sda", "i2c_scl", "spi_sck", "spi_mosi", "spi_miso", "spi_cs", "uart_tx", "uart_rx", "pwm", "adc", "1wire"]
FAMILIES = [("module", _T("Модуль / датчик")), ("esp32", "ESP32"), ("esp32s3", "ESP32-S3"), ("esp32c3", "ESP32-C3"),
            ("esp8266", "ESP8266"), ("stm32", "STM32"), ("rp2040", "RP2040"), ("avr", "AVR (Arduino)")]


def projects_dir():
    d = data_file("boards")
    os.makedirs(d, exist_ok=True)
    return d


def _slug(s):
    s = re.sub(r"[^\w\-]+", "_", s, flags=re.UNICODE).strip("_")
    return s[:60] or "project"


# ================================ редактор компонента ================================
class PartEditorDialog(QDialog):
    def __init__(self, part=None, parent=None, allow_library=True):
        super().__init__(parent)
        self.setWindowTitle(_T("Компонент — піни й опис"))
        self.resize(980, 680)
        part = part or library.generic_module(4, 0, _T("Мій модуль"))
        self.part = part
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = LineEdit()
        self.name.setText(part.get("name", ""))
        form.addRow(_T("Назва:"), self.name)
        row = QHBoxLayout()
        self.cat = EditableComboBox()
        self.cat.addItems([_T("Плати МК"), _T("Датчики"), _T("Дисплеї"), _T("Модулі зв'язку"), _T("Виконавчі"), _T("Живлення"), _T("Пасивні"), _T("Власні")])
        self.cat.setText(part.get("category", _T("Власні")))
        row.addWidget(self.cat)
        self.fam = ComboBox()
        for k, v in FAMILIES:
            self.fam.addItem(v, userData=k)
        self.fam.setCurrentIndex(max(0, [k for k, _ in FAMILIES].index(part.get("family", "module")) if part.get("family", "module") in [k for k, _ in FAMILIES] else 0))
        self.fam.setToolTip(_T("Для плат МК: вмикає перевірки (strapping, АЦП, апаратні інтерфейси) і генерацію pins.h"))
        row.addWidget(QLabel(_T("Тип:")))
        row.addWidget(self.fam)
        self.color = part.get("color", "#374151")
        self.btn_color = PushButton(FIF.PALETTE, _T("Колір"))
        self.btn_color.clicked.connect(self._pick_color)
        self._paint_color()
        row.addWidget(self.btn_color)
        form.addRow(_T("Категорія:"), row)
        self.doc = LineEdit()
        self.doc.setText(part.get("doc", ""))
        self.doc.setPlaceholderText(_T("посилання на datasheet / документацію"))
        form.addRow(_T("Документація:"), self.doc)
        self.notes = QPlainTextEdit(part.get("notes", ""))
        self.notes.setMaximumHeight(60)
        form.addRow(_T("Опис:"), self.notes)
        self.feats = QPlainTextEdit("\n".join(f"{a} = {b}" for a, b in part.get("features", [])))
        self.feats.setPlaceholderText(_T("Що є на платі, по рядку: 💡 LED = GPIO2   /   🔘 RESET = EN   /   🔘 BOOT = GPIO0"))
        self.feats.setMaximumHeight(70)
        form.addRow(_T("На платі:"), self.feats)
        lay.addLayout(form)

        bar = QHBoxLayout()
        for ic, t, fn in ((FIF.ADD, _T("Пін"), self._add), (FIF.REMOVE, _T("Видалити"), self._del),
                          (FIF.UP, "", lambda: self._move(-1)), (FIF.DOWN, "", lambda: self._move(1)),
                          (FIF.PASTE, _T("Швидке заповнення…"), self._bulk)):
            b = PushButton(ic, t)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch(1)
        hint = set_secondary(CaptionLabel(_T("Сторона: L — зліва, R — справа, T — зверху, B — знизу")))
        bar.addWidget(hint)
        lay.addLayout(bar)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([_T("Сторона"), _T("Назва"), _T("Тип"), _T("Функції / опис"), _T("Роль (для перевірок)"),
                                              _T("Напруга, В"), "GPIO №", _T("Примітка")])
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 130)
        self.table.setColumnWidth(2, 140)
        self.table.setColumnWidth(4, 130)
        self.table.verticalHeader().setDefaultSectionSize(30)
        lay.addWidget(self.table, 1)
        for p in part.get("pins", []):
            self._add(p)
        bottom = QHBoxLayout()
        self.chk_lib = CheckBox(_T("Зберегти також у «Мої компоненти»"))
        self.chk_lib.setChecked(allow_library)
        bottom.addWidget(self.chk_lib)
        bottom.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        bottom.addWidget(bb)
        lay.addLayout(bottom)

    def _paint_color(self):
        self.btn_color.setStyleSheet(f"PushButton {{ border-left: 14px solid {self.color}; }}")

    def _pick_color(self):
        c = QColorDialog.getColor(QColor(self.color), self, _T("Колір корпусу"))
        if c.isValid():
            self.color = c.name()
            self._paint_color()

    def _combo(self, items, cur, labels=None):
        c = QComboBox()
        for i, it in enumerate(items):
            c.addItem(labels[i] if labels else (it or "—"), it)
        idx = items.index(cur) if cur in items else 0
        c.setCurrentIndex(idx)
        return c

    def _add(self, p=None):
        p = p if isinstance(p, dict) else {"name": f"P{self.table.rowCount() + 1}", "kind": "io", "side": "L"}
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setCellWidget(r, 0, self._combo(["L", "R", "T", "B"], p.get("side", "L")))
        self.table.setItem(r, 1, QTableWidgetItem(p.get("name", "")))
        self.table.setCellWidget(r, 2, self._combo(KINDS, p.get("kind", "io"), [f"{k} — {KIND_UA[k]}" for k in KINDS]))
        self.table.setItem(r, 3, QTableWidgetItem(p.get("funcs", "")))
        self.table.setCellWidget(r, 4, self._combo(ROLES, p.get("role", "")))
        self.table.setItem(r, 5, QTableWidgetItem("" if p.get("volt") is None else f"{p['volt']:g}"))
        self.table.setItem(r, 6, QTableWidgetItem("" if p.get("gpio") is None else str(p["gpio"])))
        self.table.setItem(r, 7, QTableWidgetItem(p.get("note", "")))
        self.table.item(r, 1).setData(Qt.ItemDataRole.UserRole, {"flags": p.get("flags", []), "volt_range": p.get("volt_range")})

    def _del(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()} or {self.table.currentRow()}, reverse=True)
        for r in rows:
            if r >= 0:
                self.table.removeRow(r)

    def _row(self, r):
        it = self.table.item(r, 1)
        p = {"side": self.table.cellWidget(r, 0).currentData(), "name": (it.text() if it else "").strip() or f"P{r + 1}",
             "kind": self.table.cellWidget(r, 2).currentData(), "funcs": (self.table.item(r, 3) or QTableWidgetItem()).text(),
             "role": self.table.cellWidget(r, 4).currentData() or ""}
        extra = (it.data(Qt.ItemDataRole.UserRole) if it else None) or {}
        p["flags"] = list(extra.get("flags") or [])
        if extra.get("volt_range"):
            p["volt_range"] = extra["volt_range"]
        v = (self.table.item(r, 5) or QTableWidgetItem()).text().replace(",", ".").strip()
        if v:
            try:
                p["volt"] = float(v)
            except ValueError:
                pass
        g = (self.table.item(r, 6) or QTableWidgetItem()).text().strip()
        if g:
            p["gpio"] = int(g) if g.isdigit() else g
        note = (self.table.item(r, 7) or QTableWidgetItem()).text().strip()
        if note:
            p["note"] = note
        return p

    def _move(self, d):
        r = self.table.currentRow()
        if r < 0 or not (0 <= r + d < self.table.rowCount()):
            return
        rows = [self._row(i) for i in range(self.table.rowCount())]
        rows[r], rows[r + d] = rows[r + d], rows[r]
        self.table.setRowCount(0)
        for p in rows:
            self._add(p)
        self.table.selectRow(r + d)

    def _bulk(self):
        text, ok = QInputDialog.getMultiLineText(
            self, _T("Швидке заповнення пінів"),
            _T("Кожен рядок — сторона і список пінів через кому, напр.:\n"
            "L: VCC, GND, SCL, SDA\nR: INT, AD0\n\nабо по одному піну в рядку:  назва ; сторона ; тип ; функції\n"
            "Тип визначається автоматично (VCC/3V3/5V → живлення, GND → земля, SDA/SCL/TX/RX… → роль).\n"
            "Наявні піни буде замінено."), "L: VCC, GND, SCL, SDA")
        if not ok or not text.strip():
            return
        pins = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            m = re.match(r"^([LRTB])\s*:\s*(.+)$", line, re.I)
            if m:
                for nm in m.group(2).split(","):
                    if nm.strip():
                        pins.append(self._guess(nm.strip(), m.group(1).upper()))
            else:
                parts = [x.strip() for x in line.split(";")]
                p = self._guess(parts[0], (parts[1] if len(parts) > 1 and parts[1] else "L").upper()[:1])
                if len(parts) > 2 and parts[2] in KINDS:
                    p["kind"] = parts[2]
                if len(parts) > 3:
                    p["funcs"] = parts[3]
                pins.append(p)
        self.table.setRowCount(0)
        for p in pins:
            self._add(p)

    @staticmethod
    def _guess(name, side):
        u = name.upper()
        p = {"name": name, "side": side, "kind": "io", "funcs": ""}
        if u in ("GND", "G", "VSS", "−", "-", "AGND") or u.startswith("GND"):
            p["kind"] = "gnd"
        elif u in ("VCC", "VDD", "VIN", "3V3", "3.3V", "5V", "+5V", "V+", "+", "VBUS") or u.startswith("VCC"):
            p["kind"] = "power"
            p["volt"] = 5.0 if "5" in u else 3.3 if "3" in u else None
            if p["volt"] is None:
                p.pop("volt")
        roles = {"SDA": "i2c_sda", "SCL": "i2c_scl", "SCK": "spi_sck", "SCLK": "spi_sck", "MOSI": "spi_mosi", "SDI": "spi_mosi",
                 "MISO": "spi_miso", "SDO": "spi_miso", "CS": "spi_cs", "NSS": "spi_cs", "CSN": "spi_cs", "SS": "spi_cs",
                 "TX": "uart_tx", "TXD": "uart_tx", "RX": "uart_rx", "RXD": "uart_rx", "PWM": "pwm", "AO": "adc", "A0": "adc"}
        if u in roles:
            p["role"] = roles[u]
            p["kind"] = "out" if roles[u] in ("uart_tx", "spi_miso") else "in" if roles[u] in ("uart_rx", "spi_sck", "spi_mosi", "spi_cs", "i2c_scl", "pwm") else "io"
        return p

    def _accept(self):
        if not self.name.text().strip():
            QMessageBox.warning(self, _T("Компонент"), _T("Вкажіть назву."))
            return
        pins = [self._row(r) for r in range(self.table.rowCount())]
        if not pins:
            QMessageBox.warning(self, _T("Компонент"), _T("Додайте хоча б один пін."))
            return
        feats = []
        for line in self.feats.toPlainText().splitlines():
            if "=" in line:
                a, b = line.split("=", 1)
                feats.append([a.strip(), b.strip()])
            elif line.strip():
                feats.append([line.strip(), ""])
        self.result_part = dict(self.part, name=self.name.text().strip(), category=self.cat.text().strip() or _T("Власні"),
                                family=self.fam.currentData(), color=self.color, doc=self.doc.text().strip(),
                                notes=self.notes.toPlainText().strip(), features=feats, pins=pins)
        if not self.result_part.get("id"):
            self.result_part["id"] = "user_" + uuid.uuid4().hex[:8]
        self.accept()


# ================================ дріт ================================
class WireDialog(QDialog):
    def __init__(self, wire, title, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Дріт"))
        self.wire = wire
        lay = QFormLayout(self)
        lay.addRow(QLabel(title))
        self.label = LineEdit()
        self.label.setText(wire.get("label", ""))
        self.label.setPlaceholderText(_T("напр. I2C_SDA, LED_STATUS (порожньо — автоматично)"))
        lay.addRow(_T("Підпис / назва мережі:"), self.label)
        self.color = wire.get("color", "")
        self.btn = PushButton(FIF.PALETTE, _T("Колір (авто)") if not self.color else _T("Колір"))
        self.btn.clicked.connect(self._pick)
        b2 = PushButton(_T("Авто"))
        b2.clicked.connect(lambda: (setattr(self, "color", ""), self.btn.setText(_T("Колір (авто)")), self.btn.setStyleSheet("")))
        row = QHBoxLayout()
        row.addWidget(self.btn)
        row.addWidget(b2)
        lay.addRow(_T("Колір:"), row)
        if self.color:
            self.btn.setStyleSheet(f"PushButton {{ border-left: 14px solid {self.color}; }}")
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.btn_del = bb.addButton(_T("Видалити дріт"), QDialogButtonBox.ButtonRole.DestructiveRole)
        self.btn_del.setIcon(FIF.DELETE.icon())
        self.deleted = False
        self.btn_del.clicked.connect(lambda: (setattr(self, "deleted", True), self.accept()))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def _pick(self):
        c = QColorDialog.getColor(QColor(self.color or "#38bdf8"), self, _T("Колір дроту"))
        if c.isValid():
            self.color = c.name()
            self.btn.setText(_T("Колір"))
            self.btn.setStyleSheet(f"PushButton {{ border-left: 14px solid {self.color}; }}")


# ================================ бібліотека з drag&drop ================================
class LibTree(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def startDrag(self, actions):
        it = self.currentItem()
        pid = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not pid:
            return
        md = QMimeData()
        md.setText("part:" + pid)
        d = QDrag(self)
        d.setMimeData(md)
        d.exec(Qt.DropAction.CopyAction)


def _mirrored(icon):
    """Дзеркальна копія іконки Fluent (для «Повторити»)."""
    from PyQt6.QtGui import QIcon, QTransform
    pm = icon.icon().pixmap(32, 32)
    return QIcon(pm.transformed(QTransform().scale(-1, 1)))


# ================================ сторінка ================================
def _hours(h):
    if h is None:
        return "—"
    if h >= 48:
        return _TF('{0:.1f} доби', h / 24)
    if h >= 1:
        return _TF('{0:.1f} год', h)
    return _TF('{0:.0f} хв', h * 60)


class BoardDesignerPage(QWidget):
    open_monitor = pyqtSignal(str, int, str)     # порт, швидкість, ELF
    request_flash = pyqtSignal(str, str)         # сімейство МК, файл/папка прошивки

    def __init__(self, parent=None):
        super().__init__(parent)
        self.path = None
        self.undo, self.redo = [], []
        self._loading = False
        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["lg"], SPACE["md"], SPACE["lg"], SPACE["md"])
        root.setSpacing(SPACE["sm"])
        hdr = PageHeader("🧩", _T("Конструктор плат"),
                         _T("Проєкти підключень: плата МК, датчики й модулі, дроти між пінами, підписи, перевірка помилок, pins.h"))
        self.chip = StatusBadge("", "neutral")
        hdr.right.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hdr)

        self.scene = BoardScene()
        self.view = BoardView(self.scene)
        root.addWidget(self._build_toolbar())
        self.split = split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(SPACE["sm"])
        self.proj_panel = self._build_projects()
        split.addWidget(self.proj_panel)
        self.center = QStackedWidget()
        self.empty = EmptyState(self.new_project, self.open_example, self.start_tour, self._open_file)
        self.center.addWidget(self.empty)
        canvas = QWidget()
        cl = QVBoxLayout(canvas)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(4)
        cl.addWidget(self.view, 1)
        self.status = set_secondary(CaptionLabel(self.HINT))
        self.status.setContentsMargins(SPACE["xs"], SPACE["xxs"], SPACE["xs"], SPACE["xxs"])
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status.setToolTip(_T("Підказка / стан. Повна довідка — кнопка «❓» вгорі праворуч."))
        cl.addWidget(self.status)
        self.center.addWidget(canvas)
        self.canvas_box = canvas
        split.addWidget(self.center)
        split.addWidget(self._build_side())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        sizes = settings.get("board_split") or [210, 900, 430]
        split.setSizes(sizes if len(sizes) == 3 else [210, 900, 430])
        split.splitterMoved.connect(lambda *_: settings.put(board_split=self.split.sizes()))
        root.addWidget(split, 1)
        show = settings.get("board_show_projects") is not False
        self.proj_panel.setVisible(show)
        self.btn_projects.setChecked(show)

        self.scene.changed.connect(self._on_changed)
        self.scene.status.connect(lambda t: self.status.setText(t) if t else None)
        self.scene.pin_info.connect(lambda t: self.status.setText(t) if t else None)
        self.scene.edit_requested.connect(self._edit_instance)
        self.scene.wire_edit_requested.connect(self._edit_wire)
        self.scene.selectionChanged.connect(self._on_selection)
        self.view.dropped_part.connect(lambda pid, pos: self.add_part(pid, pos))
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(700)
        self._save_timer.timeout.connect(self.save)
        for seq, fn in (("Ctrl+Z", self.do_undo), ("Ctrl+Y", self.do_redo), ("Ctrl+Shift+Z", self.do_redo),
                        ("Ctrl+S", self.save), ("Ctrl+0", self.view.fit)):
            QShortcut(QKeySequence(seq), self, activated=fn)

        self._fill_library()
        self.reload_projects()
        last = settings.get("board_last_project")
        if last and os.path.exists(last):
            self.open_path(last)
        else:
            self._set_enabled(False)
        if not settings.get("board_tour_done"):
            QTimer.singleShot(600, self._first_tour)

    # ------------------------------ ліва панель: проєкти ------------------------------
    def _build_projects(self):
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 4, 0)
        l.setSpacing(6)
        r = QHBoxLayout()
        t = set_font_px(StrongBodyLabel(_T("Проєкти")), FONT_PX["body_strong"])
        r.addWidget(t)
        r.addStretch(1)
        b = TransparentToolButton(FIF.FOLDER)
        b.setToolTip(_T("Відкрити файл проєкту (.board.json) з будь-якої папки"))
        b.clicked.connect(self._open_file)
        r.addWidget(b)
        b = TransparentToolButton(FIF.SHARE)
        b.setToolTip(_T("Зберегти копію поточного проєкту у файл (щоб передати колезі)"))
        b.clicked.connect(self._export_project)
        r.addWidget(b)
        l.addLayout(r)
        b = PrimaryPushButton(FIF.ADD, _T("Новий проєкт"))
        b.clicked.connect(self.new_project)
        l.addWidget(b)
        self.proj_list = QListWidget()
        self.proj_list.setWordWrap(True)
        self.proj_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.proj_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.proj_list.setSpacing(2)
        self.proj_list.itemClicked.connect(lambda it: self.open_path(it.data(Qt.ItemDataRole.UserRole)))
        self.proj_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.proj_list.customContextMenuRequested.connect(self._proj_menu)
        l.addWidget(self.proj_list, 1)
        info = set_secondary(CaptionLabel(_T("Зберігається автоматично · правий клік — меню")))
        info.setWordWrap(True)
        info.setToolTip(_TF('Папка проєктів: {0}', projects_dir()))
        l.addWidget(info)
        w.setMinimumWidth(170)
        return w

    def reload_projects(self):
        self.proj_list.clear()
        files = sorted(glob.glob(os.path.join(projects_dir(), "*.board.json")), key=os.path.getmtime, reverse=True)
        for f in files:
            try:
                with open(f, encoding="utf-8") as fh:
                    d = json.load(fh)
                name = d.get("name") or os.path.basename(f)
                n_inst = len(d.get("instances", []))
                boards = [p.get("name", "") for k, p in d.get("parts", {}).items() if library.is_mcu(p)]
            except Exception:
                name, n_inst, boards = os.path.basename(f) + _T(" (пошкоджений)"), 0, []
            it = QListWidgetItem(_TF('{0}\n   {1} · {2} комп.', name, time.strftime('%d.%m %H:%M', time.localtime(os.path.getmtime(f))), n_inst) + (f" · {boards[0][:22]}" if boards else ""))
            it.setData(Qt.ItemDataRole.UserRole, f)
            it.setToolTip(f)
            if f == self.path:
                it.setSelected(True)
                f_ = it.font()
                f_.setBold(True)
                it.setFont(f_)
            self.proj_list.addItem(it)

    def _proj_menu(self, pos):
        it = self.proj_list.itemAt(pos)
        if not it:
            return
        path = it.data(Qt.ItemDataRole.UserRole)
        m = QMenu(self)
        m.addAction(_T("✏ Перейменувати"), lambda: self._rename(path))
        m.addAction(_T("⧉ Дублювати"), lambda: self._duplicate(path))
        m.addAction(_T("📂 Показати у папці"), lambda: __import__("PyQt6.QtGui", fromlist=["QDesktopServices"]).QDesktopServices.openUrl(
            __import__("PyQt6.QtCore", fromlist=["QUrl"]).QUrl.fromLocalFile(os.path.dirname(path))))
        m.addSeparator()
        m.addAction(_T("🗑 Видалити"), lambda: self._delete(path))
        m.exec(self.proj_list.mapToGlobal(pos))

    def new_project(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(_T("Новий проєкт"))
        f = QFormLayout(dlg)
        name = LineEdit()
        name.setText(_TF('Проєкт {0}', time.strftime('%d.%m %H:%M')))
        f.addRow(_T("Назва:"), name)
        board = ComboBox()
        board.addItem(_T("— порожній —"), userData="")
        for p in library.BOARDS + [p for p in library.user_parts() if library.is_mcu(p)]:
            board.addItem(p["name"], userData=p["id"])
        f.addRow(_T("Плата:"), board)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if hasattr(self, "_preferred_family") and self._preferred_family:
            for i in range(board.count()):
                pid = board.itemData(i)
                if pid and (library.get(pid) or {}).get("family", "").startswith(self._preferred_family):
                    board.setCurrentIndex(i)
                    break
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.save()
        p = model.new_project(name.text().strip() or _T("Проєкт"))
        path = os.path.join(projects_dir(), _slug(p["name"]) + ".board.json")
        k = 2
        while os.path.exists(path):
            path = os.path.join(projects_dir(), f"{_slug(p['name'])}_{k}.board.json")
            k += 1
        model.save(p, path)
        self.open_path(path)
        if board.currentData():
            self.add_part(board.currentData(), QPointF(0, 0))
            self.view.fit()

    # ------------------------------ навчання ------------------------------
    def _first_tour(self):
        if self.isVisible() and not settings.get("board_tour_done"):
            self.start_tour()

    def show_help(self):
        HelpDialog(self, self.start_tour, self.open_example).exec()

    def open_example(self):
        self.save()
        p = build_example()
        path = os.path.join(projects_dir(), _slug(p["name"]) + ".board.json")
        k = 2
        while os.path.exists(path):
            path = os.path.join(projects_dir(), f"{_slug(p['name'])}_{k}.board.json")
            k += 1
        model.save(p, path)
        self.open_path(path)
        QTimer.singleShot(50, self.view.fit)

    def start_tour(self):
        if getattr(self, "_tour", None):
            return

        def show_proj():
            if self.proj_panel.isHidden():
                self._toggle_projects()

        def page(k):
            return lambda: self.side.show_page(k)

        def analysis(w):
            return lambda: self.side.setCurrentWidget(w)
        has = bool(self.path)
        steps = [
            {"title": _T("👋 Конструктор плат"),
             "text": _T("Тут ви збираєте схему підключення: плата мікроконтролера, датчики, модулі й дроти між пінами.<br><br>"
                     "Конструктор <b>перевіряє помилки</b> (конфлікти пінів, живлення, I2C), робить <b>pins.h і заготовку "
                     "коду</b>, а прошивку можна <b>запустити в емуляторі</b>.<br><br>Екскурсія — 1 хвилина. "
                     "Клавіші: → / Enter — далі, Esc — вийти.")},
            {"target": lambda: self.proj_panel, "before": show_proj, "title": _T("📁 Проєкти"),
             "text": _T("Список ваших схем. Кожен проєкт <b>зберігається автоматично</b>.<br>"
                     "Правий клік — перейменувати, дублювати, видалити. Кнопкою <b>☰</b> зліва вгорі панель можна сховати, "
                     "щоб було більше місця для схеми.")},
            {"target": lambda: self.side, "before": page("lib"), "title": _T("📚 Бібліотека компонентів"),
             "text": _T("Плати (ESP32, STM32, Arduino, RP2040…), датчики, дисплеї, реле, живлення.<br>"
                     "<b>Перетягніть</b> компонент на полотно або <b>двічі клікніть</b>. Пошук розуміє «BME», «реле», «LoRa».<br>"
                     "Правий клік — створити свою копію компонента.")},
            {"target": lambda: self.center, "title": _T("🧩 Полотно"),
             "text": _T("<b>Дріт:</b> клік по піну → клік по іншому піну (Esc — скасувати).<br>"
                     "<b>Властивості:</b> подвійний клік по компоненту чи дроту.<br>"
                     "<b>Рух:</b> колесо — масштаб, Shift+перетягування або середня кнопка — зсув, Delete — видалити.<br>"
                     "Кант навколо піна: <span style='color:#ef4444'>червоний</span> — помилка, "
                     "<span style='color:#f59e0b'>жовтий</span> — увага.<br>")
                     + ("" if has else _T("<br>Зараз проєкту немає — створіть новий або відкрийте навчальний приклад."))},
            {"target": lambda: self.toolbar, "title": _T("🛠 Панель інструментів"),
             "text": _T("Зліва — редагування: скасувати / повторити, вписати все, нотатка, назви мереж, свій компонент.<br>"
                     "Справа — результат роботи: <b>🧾 Код</b>, <b>🔗 Залізо</b> (прошити й відкрити монітор), "
                     "<b>▶ Симуляція</b>, <b>📁 Файл</b> (імпорт CubeMX, експорт PNG/PDF, BOM, KiCad).")},
            {"target": lambda: self.side, "before": page("props"), "title": _T("✏ Властивості"),
             "text": _T("Виділіть компонент — тут його підпис, параметри (колір і резистор LED, ємність батареї, ККД DC-DC) "
                     "і таблиця пінів.<br>У колонці <b>«Мітка»</b> дайте пінам імена (LED_STATUS, RELAY_FAN) — "
                     "вони потраплять у pins.h і заготовку коду.")},
            {"target": lambda: self.side, "before": analysis(self.check_page), "title": _T("🔎 Аналіз"),
             "text": _T("Три вкладки:<br>• <b>📌 Розпіновка</b> — усі піни МК і куди вони йдуть, pins.h;<br>"
                     "• <b>⚡ Живлення</b> — струм по шинах, запас перетворювачів, час роботи від батареї;<br>"
                     "• <b>✅ Перевірка</b> — список помилок. Клік по рядку — показати на схемі.<br>"
                     "Кількість помилок видно прямо на кнопці «Аналіз».")},
            {"target": lambda: self.side, "before": page("sim"), "title": _T("▶ Симуляція без плати"),
             "text": _T("Вкажіть зібрану прошивку (.elf / .bin або папку збірки) і натисніть «Запустити».<br>"
                     "<b>STM32</b> працює в Renode: UART, рівні пінів, світлодіоди на схемі, кнопки.<br>"
                     "<b>ESP32</b> — у QEMU: видно лог запуску й падіння.<br>Емулятор встановлюється однією кнопкою.")},
            {"target": lambda: self.btn_help, "before": page("lib"), "title": _T("❓ Повернутися до навчання"),
             "text": _T("Тут — ця екскурсія, довідка з усіма клавішами і <b>навчальний приклад</b> "
                     "(метеостанція на ESP32: датчик, світлодіод, кнопка, реле), який можна вільно змінювати.")
                     + ("" if has else _T("<br><br>Спробуйте: «＋ Новий проєкт» або «🎓 Відкрити навчальний приклад»."))},
        ]
        self._tour = Tour(self, steps)
        self._tour.finished.connect(lambda: setattr(self, "_tour", None))
        self._tour.start()

    def start_for_family(self, family):
        """Виклик зі сторінок ESP32/STM32: якщо немає відкритого проєкту — запропонувати створити."""
        self._preferred_family = family
        if not self.path:
            QTimer.singleShot(50, self.new_project)

    def _rename(self, path):
        try:
            p = model.load(path)
        except Exception as e:
            QMessageBox.warning(self, _T("Проєкт"), str(e))
            return
        name, ok = QInputDialog.getText(self, _T("Перейменувати"), _T("Нова назва:"), text=p["name"])
        if not ok or not name.strip():
            return
        if path == self.path:
            self.scene.project["name"] = name.strip()
            self.save()
        else:
            p["name"] = name.strip()
            model.save(p, path)
        self.reload_projects()
        self._update_title()

    def _duplicate(self, path):
        p = model.load(path)
        p["name"] += _T(" (копія)")
        np = os.path.join(projects_dir(), _slug(p["name"]) + f"_{uuid.uuid4().hex[:4]}.board.json")
        model.save(p, np)
        self.reload_projects()

    def _delete(self, path):
        if QMessageBox.question(self, _T("Видалити"), _TF('Видалити проєкт?\n{0}', path)) != QMessageBox.StandardButton.Yes:
            return
        os.remove(path)
        if path == self.path:
            self.path = None
            self.scene.load_project(model.new_project())
            self._set_enabled(False)
        self.reload_projects()

    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Відкрити проєкт"), projects_dir(), _T("Проєкт плати (*.board.json *.json)"))
        if path:
            self.open_path(path)

    def _export_project(self):
        if not self.path:
            return
        dst, _ = QFileDialog.getSaveFileName(self, _T("Експорт проєкту"), os.path.basename(self.path), _T("Проєкт плати (*.board.json)"))
        if dst:
            model.save(model.clone(self.scene.project), dst)

    def open_path(self, path):
        if self.path and self.path != path:
            self.save()
        try:
            p = model.load(path)
        except Exception as e:
            QMessageBox.warning(self, _T("Проєкт"), _TF('Не вдалося відкрити:\n{0}', e))
            return
        if self.path != path and getattr(self, "sim_panel", None) and self.sim_panel.sess:
            self.sim_panel.stop()
        self.path = path
        self._loading = True
        self.scene.load_project(p)
        self._loading = False
        self.undo = [model.snapshot(p)]
        self.redo = []
        settings.put(board_last_project=path)
        self._set_enabled(True)
        self.chip.set(_T("✓ збережено"), "ok")
        self.reload_projects()
        self._refresh_side()
        self._update_title()
        QTimer.singleShot(0, self.view.fit)

    def save(self):
        if not self.path:
            return
        try:
            model.save(self.scene.project, self.path)
            self.chip.set(_T("✓ збережено"), "ok")
            self.reload_projects()
        except Exception as e:
            self.chip.set(_T("помилка збереження"), "err")
            self.status.setText(_TF('Не вдалося зберегти: {0}', e))

    def _set_enabled(self, on):
        self.view.setEnabled(on)
        self.center.setCurrentWidget(self.canvas_box if on else self.empty)
        for b in self.tb_widgets:
            b.setEnabled(on)
        if not on:
            self.chip.set(_T("Створіть або відкрийте проєкт"), "dim")

    def _update_title(self):
        p = self.scene.project
        self.proj_name.setText(p["name"])
        self.proj_name.setToolTip(f"{p['name']}\n{self.path or ''}")

    # ------------------------------ панель інструментів ------------------------------
    HINT = (_T("Перетягніть компонент з бібліотеки · клік по піну → клік по піну = дріт · подвійний клік — властивості · "
            "колесо — масштаб · Shift+перетягування — рух"))

    def _build_toolbar(self):
        bar = QFrame()
        bar.setObjectName("bdToolbar")
        r = QHBoxLayout(bar)
        r.setContentsMargins(SPACE["sm"], SPACE["xs"], SPACE["sm"], SPACE["xs"])
        r.setSpacing(SPACE["xs"])
        self.tb_widgets = []

        def sep():
            f = QFrame()
            f.setObjectName("bdSep")
            f.setFixedSize(1, 22)
            r.addSpacing(4)
            r.addWidget(f)
            r.addSpacing(4)

        def tool(icon, tip, fn, needs_project=True, checkable=False):
            b = TransparentToolButton(icon)
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.clicked.connect(fn)
            r.addWidget(b)
            if needs_project:
                self.tb_widgets.append(b)
            return b

        def btn(icon, text, tip, fn=None, menu=None, needs_project=True):
            if menu:
                # DropDownPushButton з qfluentwidgets вимагає RoundMenu (падає на QMenu: немає .view),
                # тому звичайний QMenu показуємо самі під кнопкою
                b = TransparentPushButton(icon, f"{text} ▾".strip())
                b.clicked.connect(lambda *_, b=b, m=menu: m.exec(b.mapToGlobal(QPoint(0, b.height()))))
            else:
                b = TransparentPushButton(icon, text)
                b.clicked.connect(fn)
            b.setToolTip(tip)
            r.addWidget(b)
            if needs_project:
                self.tb_widgets.append(b)
            return b

        self.btn_projects = tool(FIF.MENU, _T("Показати / сховати список проєктів"), self._toggle_projects, False, True)
        self.proj_name = set_font_px(StrongBodyLabel(""), FONT_PX["body_strong"])
        self.proj_name.setContentsMargins(SPACE["xs"], 0, SPACE["xs"], 0)
        self.proj_name.setMinimumWidth(60)
        self.proj_name.setMaximumWidth(280)
        self.proj_name.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        r.addWidget(self.proj_name)
        sep()
        # редагування
        tool(FIF.RETURN, _T("Скасувати (Ctrl+Z)"), self.do_undo)
        tool(_mirrored(FIF.RETURN), _T("Повторити (Ctrl+Y)"), self.do_redo)
        tool(FIF.FIT_PAGE, _T("Вписати все (Ctrl+0)"), self.view.fit)
        tool(FIF.EDIT, _T("Нотатка на полотні (подвійний клік — редагувати)"),
             lambda: self.scene.add_note(self.view.mapToScene(self.view.viewport().rect().center())))
        self.chk_names = tool(FIF.TAG, _T("Показувати назви мереж біля пінів"), self._toggle_net_names, True, True)
        self.chk_names.setChecked(True)
        btn(FIF.ADD_TO, _T("Свій компонент"), _T("Створити модуль або плату, якої немає в бібліотеці: назва, піни, функції"), self._new_custom)
        r.addStretch(1)
        # результат
        btn(FIF.CODE, _T("Код"), _T("Заготовка прошивки з розпіновки: Arduino / ESP-IDF / MicroPython / pins.h"), self._show_code)
        btn(FIF.CONNECT, _T("Залізо"), _T("Порт, прошивка і ELF проєкту: прошити плату, відкрити монітор з розшифровкою падінь"), self._target)
        btn(FIF.PLAY, _T("Симуляція"), _T("Запустити прошивку в емуляторі (STM32 — Renode, ESP32 — QEMU) і побачити роботу на схемі"),
            lambda: self.side.show_page("sim"))
        m = QMenu(self)
        m.addAction(_T("📥 Імпорт розпіновки з STM32CubeMX (.ioc)…"), self._import_ioc)
        m.addSeparator()
        m.addAction(_T("🖼 Схема — PNG"), lambda: self._export_image("png"))
        m.addAction(_T("📐 Схема — SVG (векторна)"), lambda: self._export_image("svg"))
        m.addAction(_T("📄 Схема — PDF"), lambda: self._export_image("pdf"))
        m.addSeparator()
        m.addAction(_T("📝 Розпіновка — Markdown"), self._save_md)
        m.addAction(_T("📊 Розпіновка — CSV"), self._save_csv)
        m.addAction(_T("🧾 pins.h для прошивки"), self._save_header)
        m.addSeparator()
        m.addAction(_T("🧮 BOM — перелік компонентів (CSV)"), lambda: self._save_text(export.bom_csv(self.scene.project, model),
                                                                                f"{self._base_name()}_bom.csv", "CSV (*.csv)"))
        m.addAction(_T("🧮 BOM + живлення (Markdown)"), lambda: self._save_text(export.bom_markdown(self.scene.project, model),
                                                                          f"{self._base_name()}_bom.md", "Markdown (*.md)"))
        m.addAction("🔌 KiCad netlist (.net)", lambda: self._save_text(export.kicad_netlist(self.scene.project, model),
                                                                     f"{self._base_name()}.net", "KiCad netlist (*.net)"))
        m.addSeparator()
        m.addAction(_T("📤 Копія проєкту (.board.json)…"), self._export_project)
        btn(FIF.FOLDER, _T("Файл"), _T("Імпорт з CubeMX, експорт схеми (PNG/SVG/PDF), розпіновки, BOM, KiCad"), menu=m)
        sep()
        hm = QMenu(self)
        hm.addAction(_T("🧭 Екскурсія інтерфейсом"), self.start_tour)
        hm.addAction(_T("📖 Довідка й гарячі клавіші"), self.show_help)
        hm.addAction(_T("🎓 Відкрити навчальний приклад"), self.open_example)
        self.btn_help = btn(FIF.HELP, "", _T("Навчання: екскурсія, довідка, приклад проєкту"), menu=hm, needs_project=False)
        self.toolbar = bar
        self._style_toolbar()
        # метод, а не lambda: PyQt від'єднає його разом зі сторінкою
        settings.changed.connect(self._style_toolbar)
        return bar

    def _style_toolbar(self):
        if not theme_changed(self.toolbar):
            return
        self.toolbar.setStyleSheet(
            f"QFrame#bdToolbar {{ background: {color('surface')}; border: 1px solid {color('border')};"
            f" border-radius: {RADIUS['lg']}px; }}"
            f"QFrame#bdSep {{ background: {color('divider')}; border: none; }}")
        box = getattr(self, "canvas_box", None)     # під час побудови сторінки панелей ще немає
        if box is not None and hasattr(self, "pins") and self.center.currentWidget() is box:
            self._refresh_side()      # кольори пінів і струмів у таблицях — з теми

    def _toggle_projects(self):
        v = self.proj_panel.isHidden()
        self.proj_panel.setVisible(v)
        self.btn_projects.setChecked(v)
        settings.put(board_show_projects=v)

    def _toggle_net_names(self):
        self.scene.show_net_names = self.chk_names.isChecked()
        self.scene.update()

    # ------------------------------ права панель ------------------------------
    def _build_side(self):
        self.side = SidePanel()
        # бібліотека
        lib = QWidget()
        ll = QVBoxLayout(lib)
        ll.setContentsMargins(0, 6, 0, 0)
        self.lib_search = SearchLineEdit()
        self.lib_search.setPlaceholderText(_T("Пошук: ESP32, BME280, LoRa, реле…"))
        self.lib_search.textChanged.connect(self._filter_library)
        ll.addWidget(self.lib_search)
        self.lib = LibTree()
        self.lib.itemDoubleClicked.connect(self._lib_double)
        self.lib.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.lib.customContextMenuRequested.connect(self._lib_menu)
        ll.addWidget(self.lib, 1)
        self.lib_info = set_secondary(CaptionLabel(_T("Подвійний клік або перетягування на полотно — додати.")))
        self.lib_info.setWordWrap(True)
        self.lib.currentItemChanged.connect(self._lib_preview)
        ll.addWidget(self.lib_info)
        self.side.add_page("lib", _T("Бібліотека"), lib)
        # властивості
        self.props = QWidget()
        pl = QVBoxLayout(self.props)
        pl.setContentsMargins(0, 6, 0, 0)
        self.props_title = StrongBodyLabel(_T("Нічого не виділено"))
        self.props_title.setWordWrap(True)
        pl.addWidget(self.props_title)
        f = QFormLayout()
        self.p_label = LineEdit()
        self.p_label.setPlaceholderText(_T("підпис на схемі, напр. «Головна плата», «Датчик у теплиці»"))
        self.p_label.editingFinished.connect(self._apply_props)
        f.addRow(_T("Підпис:"), self.p_label)
        self.p_notes = QPlainTextEdit()
        self.p_notes.setMaximumHeight(60)
        self.p_notes.setPlaceholderText(_T("нотатки: адреса I2C, налаштування, де стоїть…"))
        self.p_notes.textChanged.connect(self._apply_notes)
        f.addRow(_T("Нотатки:"), self.p_notes)
        pl.addLayout(f)
        r = QHBoxLayout()
        self.chk_mirror = CheckBox(_T("Віддзеркалити"))
        self.chk_mirror.toggled.connect(self._apply_props)
        r.addWidget(self.chk_mirror)
        self.btn_edit_part = PushButton(FIF.EDIT, _T("Редагувати піни компонента…"))
        self.btn_edit_part.setToolTip(_T("Змінити назви/кількість пінів, функції, що є на платі (для цього проєкту і/або в бібліотеку)"))
        self.btn_edit_part.clicked.connect(self._edit_part_def)
        r.addWidget(self.btn_edit_part)
        pl.addLayout(r)
        self.params_box = QWidget()
        self.params_form = QFormLayout(self.params_box)
        self.params_form.setContentsMargins(0, 4, 0, 4)
        pl.addWidget(self.params_box)
        self.p_power = set_secondary(BodyLabel(""))
        self.p_power.setWordWrap(True)
        pl.addWidget(self.p_power)
        hint = set_secondary(CaptionLabel(_T("Піни: «Мітка» — ваше призначення (LED_STATUS, RELAY…), «Назва» — перейменувати пін згідно документації.")))
        hint.setWordWrap(True)
        pl.addWidget(hint)
        self.pins = QTableWidget(0, 5)
        self.pins.setHorizontalHeaderLabels([_T("Пін"), _T("Мітка"), _T("Підключено до"), _T("Функції"), _T("Назва")])
        self.pins.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.pins.verticalHeader().setVisible(False)
        self.pins.itemChanged.connect(self._pin_edited)
        self.pins.setMinimumHeight(240)
        pl.addWidget(self.pins, 1)
        self.props_doc = QLabel("")
        self.props_doc.setOpenExternalLinks(True)
        self.props_doc.setWordWrap(True)
        pl.addWidget(self.props_doc)
        props_scroll = QScrollArea()
        props_scroll.setWidgetResizable(True)
        props_scroll.setFrameShape(QFrame.Shape.NoFrame)
        props_scroll.setWidget(self.props)
        self.props_page = props_scroll
        self.side.add_page("props", _T("Властивості"), props_scroll)
        # розпіновка
        po = QWidget()
        ol = QVBoxLayout(po)
        ol.setContentsMargins(0, 6, 0, 0)
        self.pinout = QTableWidget(0, 6)
        self.pinout.setHorizontalHeaderLabels([_T("МК"), _T("Пін"), _T("Мережа"), _T("Підключено до"), _T("Мітка"), _T("Функції")])
        self.pinout.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.pinout.verticalHeader().setVisible(False)
        self.pinout.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pinout.cellDoubleClicked.connect(self._pinout_jump)
        ol.addWidget(self.pinout, 2)
        r = QHBoxLayout()
        for ic, t, fn in ((FIF.COPY, "Markdown", lambda: copy_text(model.pinout_markdown(self.scene.project))),
                          (FIF.COPY, "pins.h", lambda: copy_text(model.pins_header(self.scene.project))),
                          (FIF.SAVE, "pins.h…", self._save_header)):
            b = PushButton(ic, t)
            b.clicked.connect(fn)
            r.addWidget(b)
        ol.addLayout(r)
        self.header_view = QPlainTextEdit()
        self.header_view.setReadOnly(True)
        self.header_view.setFont(mono_font(9))
        ol.addWidget(self.header_view, 1)
        self.side.add_analysis(po, _T("Розпіновка"), FIF.PIN)
        # живлення
        pw = QWidget()
        wl = QVBoxLayout(pw)
        wl.setContentsMargins(0, 6, 0, 0)
        self.pw_sum = QLabel("")
        self.pw_sum.setWordWrap(True)
        wl.addWidget(self.pw_sum)
        self.pw_tree = QTreeWidget()
        self.pw_tree.setHeaderLabels([_T("Шина / споживач"), _T("Напруга"), _T("Струм тип./пік."), _T("Запас")])
        self.pw_tree.setColumnWidth(0, 190)
        self.pw_tree.setWordWrap(True)
        self.pw_tree.header().setStretchLastSection(True)
        self.pw_tree.itemDoubleClicked.connect(self._power_jump)
        wl.addWidget(self.pw_tree, 1)
        hint = set_secondary(CaptionLabel(_T("Струми — орієнтовні (типові/пікові з документації модулів). Перетворювачі враховано: через DC-DC "
                      "струм на вході = Pвих / (Vвх·ККД), через LDO — такий самий. Параметри батареї, DC-DC, LED — у «Властивостях».")))
        hint.setWordWrap(True)
        wl.addWidget(hint)
        self.side.add_analysis(pw, _T("Живлення"), FIF.POWER_BUTTON)
        # перевірка
        ck = QWidget()
        kl = QVBoxLayout(ck)
        kl.setContentsMargins(0, 6, 0, 0)
        self.check_sum = QLabel("")
        kl.addWidget(self.check_sum)
        self.checks = QListWidget()
        self.checks.setWordWrap(True)
        self.checks.itemClicked.connect(self._check_jump)
        kl.addWidget(self.checks, 1)
        self.check_page = ck
        self.side.add_analysis(ck, _T("Перевірка"), FIF.COMPLETED)
        self.side.add_page("analysis", _T("Аналіз"), self.side.analysis)
        from .sim_panel import SimPanel
        self.sim_panel = SimPanel(self)
        self.sim_panel.open_monitor.connect(self.open_monitor)
        self.sim_panel.changed.connect(lambda: self._on_changed(_T("Прошивка")))
        self.side.add_page("sim", _T("Симуляція"), self.sim_panel)
        self.side.setMinimumWidth(380)
        return self.side

    # ------------------------------ бібліотека ------------------------------
    def _fill_library(self):
        self.lib.clear()
        cats = {}
        order = [_T("Плати МК"), _T("Датчики"), _T("Дисплеї"), _T("Модулі зв'язку"), _T("Виконавчі"), _T("Живлення"), _T("Пасивні")]
        for pid, p in library.all_parts().items():
            cat = _T("⭐ Мої компоненти") if p.get("user") else p.get("category", _T("Інше"))
            if cat not in cats:
                ci = QTreeWidgetItem([cat])
                f = ci.font(0)
                f.setBold(True)
                ci.setFont(0, f)
                ci.setFlags(ci.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
                cats[cat] = ci
            it = QTreeWidgetItem([p["name"]])
            it.setData(0, Qt.ItemDataRole.UserRole, pid)
            it.setToolTip(0, p.get("notes", ""))
            cats[cat].addChild(it)
        for cat in sorted(cats, key=lambda c: (c.startswith("⭐") is False, order.index(c) if c in order else 99)):
            self.lib.addTopLevelItem(cats[cat])
            cats[cat].setExpanded(True)
        gen = QTreeWidgetItem([_T("➕ Порожній модуль (свої піни)…")])
        gen.setData(0, Qt.ItemDataRole.UserRole, "")
        self.lib.addTopLevelItem(gen)
        self._filter_library()

    def _filter_library(self, *_):
        q = self.lib_search.text().strip().lower()
        for i in range(self.lib.topLevelItemCount()):
            cat = self.lib.topLevelItem(i)
            any_vis = False
            for k in range(cat.childCount()):
                ch = cat.child(k)
                vis = not q or q in ch.text(0).lower() or q in (ch.toolTip(0) or "").lower()
                ch.setHidden(not vis)
                any_vis |= vis
            cat.setHidden(cat.childCount() > 0 and not any_vis)

    def _lib_preview(self, cur, _prev):
        pid = cur.data(0, Qt.ItemDataRole.UserRole) if cur else None
        p = library.all_parts().get(pid) if pid else None
        if not p:
            self.lib_info.setText(_T("Подвійний клік або перетягування на полотно — додати."))
            return
        feats = "<br>".join(f"{a}: {b}" for a, b in p.get("features", []))
        self.lib_info.setText(_TF('<b>{0}</b> — {1} пінів<br>{2}', p['name'], len(p['pins']), p.get('notes', ''))
                              + (f"<br>{feats}" if feats else ""))

    def _lib_double(self, it, _col):
        pid = it.data(0, Qt.ItemDataRole.UserRole)
        if pid is None:
            return
        if pid == "":
            self._new_custom()
            return
        self.add_part(pid, None)

    def _lib_menu(self, pos):
        it = self.lib.itemAt(pos)
        pid = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if not pid:
            return
        p = library.all_parts().get(pid)
        m = QMenu(self)
        m.addAction(_T("➕ Додати на полотно"), lambda: self.add_part(pid, None))
        m.addAction(_T("⧉ Створити свій на основі…"), lambda: self._new_custom(base=library.get(pid)))
        if p and p.get("user"):
            m.addAction(_T("🛠 Редагувати"), lambda: self._edit_user_part(pid))
            m.addAction(_T("🗑 Видалити з бібліотеки"), lambda: (library.delete_user_part(pid), self._fill_library()))
        m.exec(self.lib.mapToGlobal(pos))

    def add_part(self, pid, pos):
        if not self.path:
            QMessageBox.information(self, _T("Конструктор"), _T("Спершу створіть або відкрийте проєкт."))
            return
        part = self.scene.project["parts"].get(pid) or library.get(pid)
        if not part:
            return
        if pos is None:
            pos = self.scene.free_spot(part)
        inst = self.scene.add_instance(part, pos)
        if inst:
            self.side.show_page("props")
            c = self.scene.comps.get(inst["id"])
            if c and not self.view.mapToScene(self.view.viewport().rect()).boundingRect().contains(c.sceneBoundingRect()):
                self.view.centerOn(c)

    def _new_custom(self, base=None):
        if base:
            base = dict(base, id="", name=base["name"] + _T(" (мій)"))
        dlg = PartEditorDialog(base, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        part = dlg.result_part
        if dlg.chk_lib.isChecked():
            library.save_user_part(part)
            self._fill_library()
        if self.path:
            self.scene.project["parts"][part["id"]] = part
            self.add_part(part["id"], None)

    def _edit_user_part(self, pid):
        p = next((x for x in library.user_parts() if x["id"] == pid), None)
        if not p:
            return
        dlg = PartEditorDialog(p, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            library.save_user_part(dlg.result_part)
            self._fill_library()

    # ------------------------------ властивості ------------------------------
    def _selected_inst(self):
        sel = [i for i in self.scene.selectedItems() if isinstance(i, ComponentItem)]
        return sel[0].inst if len(sel) == 1 else None

    def _on_selection(self):
        if self._loading:
            return
        try:
            self._fill_props()
        except RuntimeError:      # сцена вже знищена (закриття програми)
            pass

    def _fill_props(self):
        inst = self._selected_inst()
        self._filling = True
        self.pins.blockSignals(True)
        if not inst:
            p = self.scene.project
            self.props_title.setText(_TF('Проєкт «{0}» — виділіть компонент, щоб редагувати піни', p['name']))
            self.pins.setRowCount(0)
            for w in (self.p_label, self.p_notes, self.chk_mirror, self.btn_edit_part):
                w.setEnabled(False)
            self.props_doc.setText("")
            self._fill_params(None, None)
            self.pins.blockSignals(False)
            self._filling = False
            return
        for w in (self.p_label, self.p_notes, self.chk_mirror, self.btn_edit_part):
            w.setEnabled(True)
        part = model.part_of(self.scene.project, inst)
        self.props_title.setText(f"{inst['id']} — {part['name']}")
        self.p_label.setText(inst.get("label", ""))
        self.p_notes.blockSignals(True)
        self.p_notes.setPlainText(inst.get("notes", ""))
        self.p_notes.blockSignals(False)
        self.chk_mirror.blockSignals(True)
        self.chk_mirror.setChecked(inst.get("mirror", False))
        self.chk_mirror.blockSignals(False)
        nets = model.nets(self.scene.project)
        self.pins.setRowCount(len(part["pins"]))
        for i, pin in enumerate(part["pins"]):
            _, _, pi = model.pin_info(self.scene.project, inst["id"], i)
            n, peers = model.connections_of(self.scene.project, (inst["id"], i), nets)
            vals = [pin["name"], pi.get("label", ""), ", ".join(model.pin_title(self.scene.project, r) for r in peers),
                    pi.get("funcs", ""), inst.get("pin_names", {}).get(str(i), "")]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c not in (1, 4):
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c == 0:
                    col = {"power": color("danger"), "gnd": color("text_secondary")}.get(pin["kind"])
                    if "flash" in pin.get("flags", []):
                        col = color("text_disabled")
                    elif "strap" in pin.get("flags", []):
                        col = color("warning")
                    if col:
                        it.setForeground(QColor(col))
                    tip = pin.get("note", "") or pin.get("funcs", "")
                    it.setToolTip(tip)
                self.pins.setItem(i, c, it)
        self.pins.resizeColumnToContents(0)
        self._fill_params(inst, part)
        doc = part.get("doc")
        self.props_doc.setText((part.get("notes", "") + (_TF("<br><a href='{0}'>📖 Документація</a>", doc) if doc else "")))
        self.pins.blockSignals(False)
        self._filling = False

    def _apply_notes(self):
        inst = self._selected_inst()
        if inst and not getattr(self, "_filling", False) and inst.get("notes", "") != self.p_notes.toPlainText():
            inst["notes"] = self.p_notes.toPlainText()
            self.chip.set(_T("● зміни…"), "warn")
            self._save_timer.start()

    def _apply_props(self, *_):
        inst = self._selected_inst()
        if not inst or getattr(self, "_filling", False):
            return
        changed = False
        if inst.get("label", "") != self.p_label.text().strip():
            inst["label"] = self.p_label.text().strip()
            changed = True
        if inst.get("mirror", False) != self.chk_mirror.isChecked():
            inst["mirror"] = self.chk_mirror.isChecked()
            changed = True
        if changed:
            self.scene.relayout(inst["id"])
            self._on_changed(_T("Властивості"))

    def _pin_edited(self, it):
        inst = self._selected_inst()
        if not inst or getattr(self, "_filling", False):
            return
        key = "pin_labels" if it.column() == 1 else "pin_names" if it.column() == 4 else None
        if not key:
            return
        d = inst.setdefault(key, {})
        v = it.text().strip()
        if v:
            d[str(it.row())] = v
        else:
            d.pop(str(it.row()), None)
        self.scene.relayout(inst["id"])
        self._on_changed(_T("Мітка піна"))

    def _edit_instance(self, iid):
        c = self.scene.comps.get(iid)
        if c:
            self.scene.clearSelection()
            c.setSelected(True)
        self.side.show_page("props")

    def _edit_part_def(self):
        inst = self._selected_inst()
        if not inst:
            return
        part = model.part_of(self.scene.project, inst)
        dlg = PartEditorDialog(dict(part), self, allow_library=False)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        newp = dlg.result_part
        if dlg.chk_lib.isChecked():
            lib_part = dict(newp)
            if not str(lib_part["id"]).startswith("user_"):
                lib_part["id"] = "user_" + uuid.uuid4().hex[:8]
            library.save_user_part(lib_part)
            self._fill_library()
        self.scene.project["parts"][newp["id"]] = newp
        n = len(newp["pins"])
        self.scene.project["wires"] = [w for w in self.scene.project["wires"]
                                       if not ((w["a"][0] == inst["id"] and w["a"][1] >= n) or (w["b"][0] == inst["id"] and w["b"][1] >= n))]
        self.scene.load_project(self.scene.project)
        self._on_changed(_T("Компонент змінено"))
        c = self.scene.comps.get(inst["id"])
        if c:
            c.setSelected(True)

    def _edit_wire(self, wid):
        w = next((x for x in self.scene.project["wires"] if x["id"] == wid), None)
        if not w:
            return
        title = f"{model.pin_title(self.scene.project, w['a'])}  ↔  {model.pin_title(self.scene.project, w['b'])}"
        dlg = WireDialog(w, title, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if dlg.deleted:
            self.scene.remove_wire(wid)
            return
        w["label"] = dlg.label.text().strip()
        w["color"] = dlg.color
        self.scene.annotate()
        self.scene.update()
        self._on_changed(_T("Дріт"))

    # ------------------------------ зміни / undo ------------------------------
    def _on_changed(self, what=""):
        if self._loading:
            return
        snap = model.snapshot(self.scene.project)
        if not self.undo or self.undo[-1] != snap:
            self.undo.append(snap)
            self.undo = self.undo[-80:]
            self.redo.clear()
        self.chip.set(_T("● зміни…"), "warn")
        self._save_timer.start()
        self._refresh_side()

    def _restore(self, snap):
        sel = self._selected_inst()
        self._loading = True
        self.scene.load_project(model.restore(snap))
        self._loading = False
        if sel and sel["id"] in self.scene.comps:
            self.scene.comps[sel["id"]].setSelected(True)
        self._save_timer.start()
        self._refresh_side()

    def do_undo(self):
        if len(self.undo) > 1:
            self.redo.append(self.undo.pop())
            self._restore(self.undo[-1])
            self.status.setText(_T("Скасовано"))

    def do_redo(self):
        if self.redo:
            s = self.redo.pop()
            self.undo.append(s)
            self._restore(s)

    def _refresh_side(self):
        self._fill_props()
        p = self.scene.project
        rows = model.pinout_rows(p)
        self.pinout.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, k in enumerate(("mcu", "pin", "net", "to", "label", "funcs")):
                self.pinout.setItem(r, c, QTableWidgetItem(str(row.get(k, ""))))
        self.pinout.resizeColumnsToContents()
        self.header_view.setPlainText(model.pins_header(p))
        self._refresh_power()
        if getattr(self, "sim_panel", None):
            self.sim_panel.refresh()
        issues = getattr(self.scene, "_issues", None) or model.check(p)
        self.checks.clear()
        cnt = {"err": 0, "warn": 0, "info": 0}
        icon = {"err": InfoBarIcon.ERROR, "warn": InfoBarIcon.WARNING, "info": InfoBarIcon.INFORMATION}
        for lvl, text, refs in issues:
            cnt[lvl] += 1
            it = QListWidgetItem(icon[lvl].icon(), text)
            it.setData(Qt.ItemDataRole.UserRole, [list(r) for r in refs])
            self.checks.addItem(it)
        if not issues:
            self.checks.addItem(QListWidgetItem(InfoBarIcon.SUCCESS.icon(), _T("Проблем не знайдено")))
        self.check_sum.setText(_TF('Помилок: {0}   Попереджень: {1}   Підказок: {2}', cnt['err'], cnt['warn'], cnt['info']))
        idx = self.side.analysis.indexOf(self.check_page)
        self.side.analysis.setTabText(idx, _T("Перевірка") + (f" ({cnt['err']}❌ {cnt['warn']}⚠)" if cnt["err"] or cnt["warn"] else ""))
        self.side.set_title("analysis", _T("Аналіз") + (f" · {cnt['err']}❌" if cnt["err"] else (f" · {cnt['warn']}⚠" if cnt["warn"] else "")))
        self._update_title()

    # ------------------------------ параметри / живлення ------------------------------
    def _fill_params(self, inst, part):
        while self.params_form.rowCount():
            self.params_form.removeRow(0)
        self.p_power.setText("")
        if not inst or not part:
            self.params_box.setVisible(False)
            return
        specs = part.get("params") or []
        self.params_box.setVisible(bool(specs))
        vals = power.inst_params(part, inst)
        for pr in specs:
            key = pr["key"]
            v = vals.get(key, pr.get("default"))
            unit = pr.get("unit", "")
            if pr["type"] == "choice":
                w = QComboBox()
                for val, label in pr.get("choices", []):
                    w.addItem(label, val)
                i = w.findData(str(v))
                w.setCurrentIndex(max(0, i))
                w.currentIndexChanged.connect(lambda _i, k=key, w=w: self._set_param(k, w.currentData()))
            elif pr["type"] == "int":
                w = QSpinBox()
                w.setRange(int(pr.get("min", -1000000)), int(pr.get("max", 10000000)))
                w.setValue(int(v))
                if unit:
                    w.setSuffix(" " + unit)
                w.editingFinished.connect(lambda k=key, w=w: self._set_param(k, w.value()))
            elif pr["type"] == "float":
                w = QDoubleSpinBox()
                w.setDecimals(2)
                w.setRange(float(pr.get("min", -1e6)), float(pr.get("max", 1e6)))
                w.setSingleStep(0.1)
                w.setValue(float(v))
                if unit:
                    w.setSuffix(" " + unit)
                w.editingFinished.connect(lambda k=key, w=w: self._set_param(k, round(w.value(), 3)))
            else:
                w = LineEdit()
                w.setText(str(v))
                w.editingFinished.connect(lambda k=key, w=w: self._set_param(k, w.text().strip()))
            self.params_form.addRow(pr["name"] + ":", w)
        pa = getattr(self, "_pa", None)
        info = pa["inst"].get(inst["id"]) if pa else None
        extra = []
        if info and (info["in"][0] or info["in"][1]):
            fd = info["feed"]
            src = "USB" if fd == "USB" else model.pin_title(self.scene.project, fd) if isinstance(fd, tuple) else "—"
            extra.append(_TF('⚡ Споживання: {0:.1f} мА типово / {1:.0f} мА пік (через {2})', info['in'][0], info['in'][1], src))
        if part.get("derive") == "battery":
            extra.append(_TF('🔋 Напруга: {0:g} В номінал, {1:g} В розряджена – {2:g} В заряджена', vals['volt'], vals['vmin'], vals['vmax']))
        if part.get("derive") == "battery" and pa:
            for r in pa["rails"]:
                b = r.get("battery")
                if b and b["iid"] == inst["id"] and b.get("hours"):
                    extra.append(_TF('🔋 Орієнтовний час роботи: {0} (85% ємності при {1:.0f} мА)', _hours(b['hours']), r['load'][0]))
        self.p_power.setText("\n".join(extra))

    def _set_param(self, key, value):
        inst = self._selected_inst()
        if not inst or self._filling:
            return
        ps = inst.setdefault("params", {})
        if ps.get(key) == value:
            return
        ps[key] = value
        self.scene.relayout(inst["id"])
        self._on_changed(_T("Параметр"))

    def _refresh_power(self):
        p = self.scene.project
        try:
            pa = power.analyze(p, model)
        except Exception as e:
            self.pw_sum.setText(_TF('⚠ Помилка аналізу живлення: {0}: {1}', type(e).__name__, e))
            return
        self._pa = pa
        self.pw_tree.clear()
        bad = 0
        for r in pa["rails"]:
            cap = r.get("cap")
            pct = (r["load"][0] / cap * 100) if cap else None
            peak = (r["load"][1] / cap * 100) if cap else None
            src = ", ".join(s["title"] for s in r["sources"]) or _T("немає джерела")
            it = QTreeWidgetItem([f"{r['name']}  ←  {src}", _TF('{0:g} В', r['volt']) if r["volt"] is not None else "?",
                                  _TF('{0:.0f} / {1:.0f} мА', r['load'][0], r['load'][1]),
                                  _TF('{0:.0f}% (пік {1:.0f}%) з {2:.0f} мА', pct, peak, cap) if cap else "—"])
            col = None
            if pct is not None:
                col = "err" if pct > 100 else "warn" if peak > 100 or pct > 80 else "ok"
                bad += col == "err"
            for c in range(4):
                f = it.font(c)
                f.setBold(True)
                it.setFont(c, f)
            if col:
                it.setForeground(3, QColor(kind_color(col)))
            it.setData(0, Qt.ItemDataRole.UserRole, [s["ref"][0] for s in r["sources"] if s.get("ref")][:1])
            for iid, t, pk in sorted(r["consumers"], key=lambda x: -x[1]):
                inst = model.inst_by_id(p, iid)
                part = model.part_of(p, inst) if inst else {"name": "?"}
                ch = QTreeWidgetItem([f"{iid} · {part['name']}", "", _TF('{0:.1f} / {1:.0f} мА', t, pk), ""])
                ch.setData(0, Qt.ItemDataRole.UserRole, [iid])
                it.addChild(ch)
            b = r.get("battery")
            if b:
                ch = QTreeWidgetItem([_TF('🔋 {0}: {1} мА·год, {2:g}–{3:g} В', b['iid'], b['capacity'], b['vmin'], b['vmax']),
                                      "", "", f"≈ {_hours(b['hours'])}" if b.get("hours") else "—"])
                ch.setData(0, Qt.ItemDataRole.UserRole, [b["iid"]])
                it.addChild(ch)
            self.pw_tree.addTopLevelItem(it)
            it.setExpanded(True)
        for c in (1, 2):
            self.pw_tree.resizeColumnToContents(c)
        n = len(pa["rails"])
        bats = [r["battery"] for r in pa["rails"] if r.get("battery") and r["battery"].get("hours")]
        txt = _TF('Шин живлення: {0}', n) if n else _T("Додайте джерело живлення (батарея, БЖ, USB, DC-DC) і з'єднайте піни живлення.")
        if bats:
            txt += "   ·   🔋 " + ", ".join(f"{b['iid']}: ≈ {_hours(b['hours'])}" for b in bats)
        if bad:
            txt += _TF('   ·   ❌ перевантажено: {0}', bad)
        self.pw_sum.setText(txt)

    def _power_jump(self, it, _col):
        ids = it.data(0, Qt.ItemDataRole.UserRole) or []
        c = self.scene.comps.get(ids[0]) if ids else None
        if c:
            self.scene.clearSelection()
            c.setSelected(True)
            self.view.centerOn(c)

    # ------------------------------ код / залізо / імпорт ------------------------------
    def _family(self):
        inst, part = export._mcu(self.scene.project, model)
        return part.get("family", "") if part else ""

    def _show_code(self):
        if not self.path:
            return
        CodeDialog(self.scene.project, self).exec()

    def _target(self):
        if not self.path:
            return
        dlg = TargetDialog(self.scene.project, self._family(), self)
        dlg.flash.connect(self.request_flash)
        dlg.monitor.connect(self.open_monitor)
        before = dict(self.scene.project.get("target") or {})
        dlg.exec()
        if (self.scene.project.get("target") or {}) != before:
            self._on_changed(_T("Залізо"))

    def _import_ioc(self):
        if not self.path:
            return
        path, _ = QFileDialog.getOpenFileName(self, _T("Проєкт STM32CubeMX"), "", "CubeMX (*.ioc)")
        if not path:
            return
        with open(path, encoding="utf-8", errors="replace") as f:
            mcu, pins = export.parse_ioc(f.read())
        if not pins:
            QMessageBox.information(self, "CubeMX", _T("У файлі не знайдено налаштованих пінів."))
            return
        p = self.scene.project
        inst = self._selected_inst()
        if not inst or model.part_of(p, inst).get("family") != "stm32":
            inst = next((i for i in p["instances"] if model.part_of(p, i).get("family") == "stm32"), None)
        if inst is None:
            pid = export.board_for_mcu(mcu)
            if not pid:
                QMessageBox.information(self, "CubeMX", _TF('МК {0}: додайте в проєкт плату STM32 (або свою) і повторіть імпорт.', mcu))
                return
            inst = self.scene.add_instance(library.get(pid), QPointF(0, 0))
        n = export.apply_ioc(p, model, inst, pins)
        self.scene.relayout(inst["id"])
        self._on_changed(_T("Імпорт .ioc"))
        QMessageBox.information(self, "CubeMX", _TF('{0}: застосовано мітки до {1} пінів {2} (з {3} налаштованих у .ioc).', mcu, n, inst['id'], len(pins)))

    def _check_jump(self, it):
        refs = it.data(Qt.ItemDataRole.UserRole) or []
        if not refs:
            return
        iid = refs[0][0]
        c = self.scene.comps.get(iid)
        if c:
            self.scene.clearSelection()
            c.setSelected(True)
            pt, _ = c.anchor_scene(refs[0][1])
            self.view.centerOn(pt)
            c.highlight = {r[1] for r in refs if r[0] == iid}
            c.update()

    def _pinout_jump(self, row, _col):
        iid = self.pinout.item(row, 0).text()
        c = self.scene.comps.get(iid)
        if c:
            self.view.centerOn(c)

    # ------------------------------ експорт ------------------------------
    def _base_name(self):
        return _slug(self.scene.project["name"])

    def _export_image(self, kind):
        rect = self.scene.itemsBoundingRect().adjusted(-30, -30, 30, 30)
        if rect.isEmpty():
            return
        path, _ = QFileDialog.getSaveFileName(self, _T("Експорт схеми"), f"{self._base_name()}.{kind}", f"*.{kind}")
        if not path:
            return
        self.scene.clearSelection()
        bg = canvas_color()
        if kind == "png":
            scale = 2.0
            img = QImage(int(rect.width() * scale), int(rect.height() * scale), QImage.Format.Format_ARGB32)
            img.fill(bg)
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self.scene.render(p, QRectF(img.rect()), rect)
            p.end()
            img.save(path)
        elif kind == "svg":
            from PyQt6.QtSvg import QSvgGenerator
            gen = QSvgGenerator()
            gen.setFileName(path)
            gen.setSize(rect.size().toSize())
            gen.setViewBox(QRectF(0, 0, rect.width(), rect.height()))
            gen.setTitle(self.scene.project["name"])
            p = QPainter(gen)
            p.fillRect(QRectF(0, 0, rect.width(), rect.height()), bg)
            self.scene.render(p, QRectF(0, 0, rect.width(), rect.height()), rect)
            p.end()
        else:
            pdf = QPdfWriter(path)
            pdf.setPageSize(QPageSize(QPageSize.PageSizeId.A3 if rect.width() > 1400 else QPageSize.PageSizeId.A4))
            pdf.setPageOrientation(QPageLayout.Orientation.Landscape if rect.width() > rect.height() else QPageLayout.Orientation.Portrait)
            pdf.setTitle(self.scene.project["name"])
            p = QPainter(pdf)
            target = QRectF(0, 0, pdf.width(), pdf.height())
            p.fillRect(target, bg)
            self.scene.render(p, target, rect, Qt.AspectRatioMode.KeepAspectRatio)
            # друга сторінка — розпіновка
            pdf.newPage()
            p.fillRect(target, QColor("white"))
            p.setPen(QColor("black"))
            f = p.font()
            f.setPointSize(9)
            p.setFont(f)
            text = model.pinout_markdown(self.scene.project)
            p.drawText(target.adjusted(40, 40, -40, -40), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), text)
            p.end()
        self.status.setText(_TF('Збережено: {0}', path))

    def _save_text(self, text, default, filt):
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти"), default, filt)
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.status.setText(_TF('Збережено: {0}', path))

    def _save_md(self):
        self._save_text(model.pinout_markdown(self.scene.project), f"{self._base_name()}_pinout.md", "Markdown (*.md)")

    def _save_header(self):
        self._save_text(model.pins_header(self.scene.project), "pins.h", "C header (*.h)")

    def _save_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти CSV"), f"{self._base_name()}_pinout.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow([_T("МК"), _T("Пін"), "GPIO", _T("Функції"), _T("Мережа"), _T("Підключено до"), _T("Мітка")])
            for r in model.pinout_rows(self.scene.project):
                w.writerow([r["mcu"], r["pin"], r["gpio"], r["funcs"], r["net"], r["to"], r["label"]])

    def shutdown(self):
        self.sim_panel.shutdown()
        if self._save_timer.isActive():
            self._save_timer.stop()
        self.save()
