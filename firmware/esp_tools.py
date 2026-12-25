"""Панель на сторінці ESP32: таблиця розділів, NVS, eFuse, core dump. Операції з платою йдуть через Esp32Page._start
(звільнення порту, лог, прогрес, скасування)."""
from core.i18n import _T, _TF
import os
import tempfile

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
                             QLabel, QMessageBox, QPlainTextEdit, QTableWidget, QTableWidgetItem,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (CaptionLabel, ComboBox, FluentIcon as FIF, LineEdit, PrimaryPushButton,
                            PushButton, ToolButton)

from core.app_settings import settings
from core.theme import qcolor
from core.ui import StatusBadge, copy_text, human_size, is_dark, kind_color, mono_font, set_secondary
from . import esp_extra as x

PT_TEMPLATES = {
    _T("Один застосунок, 4 МБ (типовий IDF)"): "nvs,data,nvs,0x9000,0x6000,\nphy_init,data,phy,0xf000,0x1000,\n"
                                           "factory,app,factory,0x10000,1M,\n",
    _T("OTA, 4 МБ (два app по 1.25 МБ + SPIFFS)"): "nvs,data,nvs,0x9000,0x5000,\notadata,data,ota,0xe000,0x2000,\n"
                                              "app0,app,ota_0,0x10000,0x140000,\napp1,app,ota_1,0x150000,0x140000,\n"
                                              "spiffs,data,spiffs,0x290000,0x160000,\ncoredump,data,coredump,0x3F0000,0x10000,\n",
    _T("Великий застосунок, 4 МБ (huge_app 3 МБ)"): "nvs,data,nvs,0x9000,0x5000,\notadata,data,ota,0xe000,0x2000,\n"
                                               "app0,app,ota_0,0x10000,0x300000,\nspiffs,data,spiffs,0x310000,0xE0000,\n"
                                               "coredump,data,coredump,0x3F0000,0x10000,\n",
    _T("OTA, 8 МБ"): "nvs,data,nvs,0x9000,0x5000,\notadata,data,ota,0xe000,0x2000,\napp0,app,ota_0,0x10000,0x330000,\n"
                 "app1,app,ota_1,0x340000,0x330000,\nspiffs,data,spiffs,0x670000,0x180000,\n"
                 "coredump,data,coredump,0x7F0000,0x10000,\n",
    _T("OTA, 16 МБ"): "nvs,data,nvs,0x9000,0x5000,\notadata,data,ota,0xe000,0x2000,\napp0,app,ota_0,0x10000,0x640000,\n"
                  "app1,app,ota_1,0x650000,0x640000,\nspiffs,data,spiffs,0xc90000,0x360000,\n"
                  "coredump,data,coredump,0xFF0000,0x10000,\n",
}
FLASH_SIZES = [(_T("2 МБ"), 2 << 20), (_T("4 МБ"), 4 << 20), (_T("8 МБ"), 8 << 20), (_T("16 МБ"), 16 << 20), (_T("32 МБ"), 32 << 20)]


def _tbl(cols, stretch=None):
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    h = t.horizontalHeader()
    for i in range(len(cols)):
        h.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if i == stretch
                               else QHeaderView.ResizeMode.ResizeToContents)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setFont(mono_font(10))
    return t


def _it(text, color=None, editable=False):
    it = QTableWidgetItem(str(text))
    if not editable:
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if color:
        it.setForeground(QColor(color))
    return it


def _clear(lay):
    while lay.count():
        it = lay.takeAt(0)
        if it.widget():
            it.widget().hide()
            it.widget().deleteLater()


def _tmp(name):
    d = os.path.join(tempfile.gettempdir(), "edt-esp")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)


class FlashMap(QWidget):
    """Смуга-карта flash: розділи кольорами, бутлоадер і таблиця розділів сірим."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.size = 4 << 20
        self.setMinimumHeight(54)

    def set(self, parts, size):
        self.parts, self.size = parts, size
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width() - 2, 30
        bg = QColor(255, 255, 255, 18) if is_dark() else QColor(0, 0, 0, 14)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(1, 1, w, h), 6, 6)
        total = max(self.size, max((x_.end for x_ in self.parts), default=0))

        def xs(a):
            return 1 + w * a / total
        p.setBrush(qcolor("neutral"))
        p.drawRect(QRectF(xs(0), 1, max(2, xs(0x9000) - xs(0)), h))
        f = QFont(self.font())
        f.setPointSize(8)
        p.setFont(f)
        for part in self.parts:
            col = QColor(part.color)
            if part.end > self.size:
                col = QColor(kind_color("err"))
            p.setBrush(col)
            r = QRectF(xs(part.offset), 1, max(2, xs(part.end) - xs(part.offset) - 1), h)
            p.drawRect(r)
            if r.width() > 40:
                p.setPen(QPen(QColor("white")))
                p.drawText(r.adjusted(4, 0, -2, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                           part.name)
                p.setPen(Qt.PenStyle.NoPen)
        used = sum(x_.size for x_ in self.parts) + 0x9000
        p.setPen(QPen(QColor(kind_color("dim") or "gray")))
        p.drawText(QRectF(1, h + 4, w, 18), Qt.AlignmentFlag.AlignLeft,
                   _TF('Зайнято {0} з {1} · вільно {2}', human_size(used), human_size(self.size), human_size(max(0, self.size - used))))
        p.end()


class EspToolsPanel(QWidget):
    """Інструменти flash для Esp32Page. Власного вигляду не має: вкладки (розділи, NVS, eFuse, core dump) додаються
    в tabs сторінки, а сам об'єкт лише тримає стан і обробники."""

    def __init__(self, page, tabs):
        super().__init__(page)
        self.hide()
        self.page = page
        self.parts = []
        self.tabs = tabs
        self.tabs.addTab(self._build_pt(), _T("Розділи"))
        self.tabs.addTab(self._build_nvs(), "NVS")
        self.tabs.addTab(self._build_efuse(), "eFuse")
        self.tabs.addTab(self._build_core(), "Core dump")

    def _btn(self, icon, text, fn, primary=False, device=False, tip=""):
        if not text:
            b = ToolButton(icon)
        else:
            b = PrimaryPushButton(icon, text) if primary else PushButton(icon, text)
        b.clicked.connect(fn)
        if tip:
            b.setToolTip(tip)
        if device:
            self.page.action_buttons.append(b)      # вимикаються, поки триває операція з платою
        return b

    def _port(self):
        return self.page.port.port()

    def _read_region(self, title, offset, size, on_ok, name="dump.bin"):
        port = self._port()
        path = _tmp(name)
        args = self.page._base_args(port) + ["read-flash", hex(offset), hex(size), path]

        def work(job):
            from .esp32 import run_esptool
            run_esptool(job, args)
            with open(path, "rb") as f:
                return f.read()
        self.page._start(title, work, port, on_ok=on_ok)

    def _write_region(self, title, offset, data, name):
        port = self._port()
        path = _tmp(name)
        with open(path, "wb") as f:
            f.write(data)
        args = self.page._base_args(port) + ["write-flash", hex(offset), path]

        def work(job):
            from .esp32 import run_esptool
            run_esptool(job, args)
        self.page._start(title, work, port)

    # ============================== розділи ==============================
    def _build_pt(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(self._btn(FIF.DOWNLOAD, _T("Прочитати з плати"), self.pt_read, True, True,
                                _T("Прочитати таблицю розділів з адреси 0x8000")))
        bar.addWidget(self._btn(FIF.FOLDER, _T("Відкрити…"), self.pt_open, tip=_T(".csv або .bin (partitions.bin із build/)")))
        self.pt_tpl = ComboBox()
        self.pt_tpl.addItem(_T("Шаблон…"))
        self.pt_tpl.addItems(list(PT_TEMPLATES))
        self.pt_tpl.currentIndexChanged.connect(self._pt_template)
        bar.addWidget(self.pt_tpl)
        bar.addWidget(self._btn(FIF.ADD, _T("Рядок"), self._pt_add_row))
        bar.addWidget(self._btn(FIF.REMOVE, _T("Рядок"), self._pt_del_row))
        bar.addStretch(1)
        bar.addWidget(QLabel("Flash:"))
        self.pt_flash = ComboBox()
        for t, v in FLASH_SIZES:
            self.pt_flash.addItem(t, userData=v)
        self.pt_flash.setCurrentIndex(1)
        self.pt_flash.currentIndexChanged.connect(lambda *_: self._pt_refresh())
        bar.addWidget(self.pt_flash)
        lay.addLayout(bar)
        self.pt_map = FlashMap()
        lay.addWidget(self.pt_map)
        self.pt_tbl = _tbl([_T("Назва"), _T("Тип"), _T("Підтип"), _T("Зсув"), _T("Розмір"), _T("Прапорці")], stretch=0)
        self.pt_tbl.itemChanged.connect(self._pt_edited)
        lay.addWidget(self.pt_tbl, 1)
        self.pt_issues = QHBoxLayout()
        self.pt_issues.setSpacing(6)
        lay.addLayout(self.pt_issues)
        bar = QHBoxLayout()
        bar.addWidget(self._btn(FIF.SAVE, _T("Зберегти CSV…"), self.pt_save_csv))
        bar.addWidget(self._btn(FIF.SAVE, _T("Зберегти .bin…"), self.pt_save_bin))
        bar.addWidget(self._btn(FIF.COPY, _T("Копіювати CSV"), lambda: copy_text(x.to_csv(self.parts))))
        bar.addStretch(1)
        bar.addWidget(self._btn(FIF.SEND, _T("Записати в плату (0x8000)"), self.pt_write, device=True,
                                tip=_T("Записати таблицю розділів. Дані в розділах, що змістилися, стануть недійсними")))
        lay.addLayout(bar)
        return w

    def _pt_set(self, parts, note=""):
        self.parts = list(parts)
        self.pt_tbl.blockSignals(True)
        self.pt_tbl.setRowCount(len(parts))
        for r, p in enumerate(parts):
            vals = (p.name, p.type_text, p.subtype_text, f"0x{p.offset:X}", x.fmt_size(p.size), p.flags_text)
            for c, v in enumerate(vals):
                it = _it(v, editable=True)
                if c == 0:
                    it.setForeground(QColor(p.color))
                self.pt_tbl.setItem(r, c, it)
        self.pt_tbl.blockSignals(False)
        self._pt_refresh(note)

    def _pt_refresh(self, note=""):
        size = self.pt_flash.currentData()
        self.pt_map.set(self.parts, size)
        _clear(self.pt_issues)
        if note:
            self.pt_issues.addWidget(StatusBadge(note, "info"))
        if self.parts:
            for lvl, text in x.validate(self.parts, size):
                self.pt_issues.addWidget(StatusBadge(text, lvl))
        self.pt_issues.addStretch(1)

    def _pt_edited(self, *_):
        csv = []
        for r in range(self.pt_tbl.rowCount()):
            csv.append(",".join((self.pt_tbl.item(r, c).text() if self.pt_tbl.item(r, c) else "") for c in range(6)))
        try:
            parts = x.parse_pt_csv("\n".join(csv))
        except ValueError as e:
            _clear(self.pt_issues)
            self.pt_issues.addWidget(StatusBadge(str(e), "err"))
            self.pt_issues.addStretch(1)
            return
        self.parts = parts
        self._pt_refresh()

    def _pt_add_row(self):
        last = self.parts[-1] if self.parts else None
        off = last.end if last else 0x9000
        self._pt_set(self.parts + [x.Partition("new", 0x01, 0x82, (off + 0xFFF) // 0x1000 * 0x1000, 0x10000)])

    def _pt_del_row(self):
        r = self.pt_tbl.currentRow()
        if 0 <= r < len(self.parts):
            self._pt_set(self.parts[:r] + self.parts[r + 1:])

    def _pt_template(self, idx):
        if idx <= 0:
            return
        name = self.pt_tpl.currentText()
        self._pt_set(x.parse_pt_csv(PT_TEMPLATES[name]), _TF('Шаблон: {0}', name))
        size = 16 << 20 if "16" in name else 8 << 20 if _T("8 МБ") in name else 4 << 20
        self.pt_flash.setCurrentIndex(next(i for i, (_, v) in enumerate(FLASH_SIZES) if v == size))
        self.pt_tpl.blockSignals(True)
        self.pt_tpl.setCurrentIndex(0)
        self.pt_tpl.blockSignals(False)

    def _guess_flash_size(self):
        txt = self.page.info_labels.get("Detected flash size")
        if txt and txt.text().endswith("MB"):
            try:
                v = int(txt.text()[:-2]) << 20
                i = next(i for i, (_, s) in enumerate(FLASH_SIZES) if s == v)
                self.pt_flash.setCurrentIndex(i)
            except (ValueError, StopIteration):
                pass

    def pt_read(self, then=None):
        def ok(data):
            if x.is_empty_flash(data):
                self.page.log.log(_T("За адресою 0x8000 порожньо (0xFF) — таблиці розділів немає: flash стерта "
                                  "або прошивка без неї"), "warn")
                self._pt_set([], _T("Таблиці розділів на платі немає"))
                return
            try:
                parts, md5 = x.parse_pt_bin(data)
            except ValueError as e:
                self.page.log.log(str(e), "err")
                return
            self._guess_flash_size()
            self._pt_set(parts, _T("Прочитано з плати") + ("" if md5 is not False else _T(" · ⚠ MD5 не збігається")))
            self.page.log.log(_TF('Таблиця розділів: {0} розділ(и)', len(parts)), "ok")
            if then:
                then(parts)
        self._read_region(_T("Читання таблиці розділів"), x.PT_OFFSET, x.PT_MAX, ok, "partitions.bin")

    def pt_open(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Таблиця розділів"), settings.get("esp_last_dir") or "",
                                              _T("Таблиця розділів (*.csv *.bin);;Усі (*)"))
        if not path:
            return
        try:
            with open(path, "rb") as f:
                data = f.read()
            if data[:2] == x.PT_MAGIC:
                parts, _ = x.parse_pt_bin(data)
            else:
                parts = x.parse_pt_csv(data.decode("utf-8", "replace"))
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, _T("Таблиця розділів"), str(e))
            return
        self._pt_set(parts, os.path.basename(path))

    def _pt_valid_or_ask(self):
        issues = [t for lvl, t in x.validate(self.parts, self.pt_flash.currentData()) if lvl == "err"]
        if not self.parts:
            return False
        if issues:
            return QMessageBox.question(self, _T("Таблиця з помилками"), _T("Є помилки:\n• ") + "\n• ".join(issues)
                                        + _T("\n\nВсе одно продовжити?")) == QMessageBox.StandardButton.Yes
        return True

    def pt_save_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти CSV"), "partitions.csv", "CSV (*.csv)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(x.to_csv(self.parts))

    def pt_save_bin(self):
        if not self._pt_valid_or_ask():
            return
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти .bin"), "partitions.bin", _T("Бінарник (*.bin)"))
        if path:
            with open(path, "wb") as f:
                f.write(x.build_pt_bin(self.parts))

    def pt_write(self):
        if not self._pt_valid_or_ask():
            return
        if QMessageBox.question(self, _T("Записати таблицю розділів?"),
                                _T("Таблицю буде записано на 0x8000. Якщо розділи змістилися, застосунок, NVS або "
                                "файлова система за новими адресами стануть недійсними.\n\nПродовжити?")) \
                != QMessageBox.StandardButton.Yes:
            return
        self._write_region(_T("Запис таблиці розділів"), x.PT_OFFSET, x.build_pt_bin(self.parts), "partitions_new.bin")

    # ============================== NVS ==============================
    def _build_nvs(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(self._btn(FIF.DOWNLOAD, _T("Прочитати з плати"), self.nvs_read, True, True,
                                _T("Знайти розділ nvs у таблиці розділів і прочитати його")))
        bar.addWidget(self._btn(FIF.FOLDER, _T("Відкрити .bin…"), self.nvs_open))
        self.nvs_filter = LineEdit()
        self.nvs_filter.setPlaceholderText(_T("Фільтр: простір імен, ключ або значення"))
        self.nvs_filter.textChanged.connect(self._nvs_fill)
        bar.addWidget(self.nvs_filter, 1)
        lay.addLayout(bar)
        self.nvs_info = CaptionLabel(_T("Розділ NVS зберігає налаштування: Wi-Fi, Preferences (Arduino), калібрування, "
                               "лічильники. Дані читаються як є — без розшифрування (для NVS encryption потрібен ключ)."))
        self.nvs_info.setWordWrap(True)
        set_secondary(self.nvs_info)
        lay.addWidget(self.nvs_info)
        self.nvs_tbl = _tbl([_T("Простір імен"), _T("Ключ"), _T("Тип"), _T("Значення"), "CRC"], stretch=3)
        self.nvs_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.nvs_tbl.cellDoubleClicked.connect(lambda r, c: copy_text(self.nvs_tbl.item(r, 3).text()))
        lay.addWidget(self.nvs_tbl, 1)
        bar = QHBoxLayout()
        bar.addWidget(self._btn(FIF.SAVE, _T("Експорт CSV…"), self.nvs_export,
                                tip=_T("CSV у форматі nvs_partition_gen — його можна відредагувати і зібрати назад")))
        bar.addWidget(self._btn(FIF.TILES, _T("Зібрати .bin з CSV…"), self.nvs_generate,
                                tip=_T("Офіційний генератор Espressif (esp-idf-nvs-partition-gen)")))
        bar.addStretch(1)
        bar.addWidget(self._btn(FIF.SEND, _T("Записати .bin у розділ NVS…"), self.nvs_write, device=True))
        lay.addLayout(bar)
        self.nvs_entries = []
        return w

    def _nvs_part(self, parts):
        p = x.find(parts, 0x01, 0x02, "nvs") or x.find(parts, 0x01, 0x02)
        return p or x.Partition("nvs", 0x01, 0x02, 0x9000, 0x6000)

    def nvs_read(self):
        def got_pt(parts):
            p = self._nvs_part(parts)
            self._read_region(_TF('Читання NVS (0x{0:X}, {1})', p.offset, x.fmt_size(p.size)), p.offset, p.size,
                              lambda d: self._nvs_show(d, _TF('з плати, 0x{0:X}', p.offset)), "nvs.bin")
        if self.parts:
            got_pt(self.parts)
        else:
            self.pt_read(then=got_pt)

    def nvs_open(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Образ NVS"), "", _T("Бінарник (*.bin);;Усі (*)"))
        if path:
            with open(path, "rb") as f:
                self._nvs_show(f.read(), os.path.basename(path))

    def _nvs_show(self, data, src):
        if x.is_empty_flash(data):
            self.nvs_entries = []
            self.nvs_info.setText(_TF('NVS ({0}) порожній — записів немає.', src))
            self._nvs_fill()
            return
        try:
            self.nvs_entries, pages = x.parse_nvs(data)
        except Exception as e:
            self.page.log.log(_TF('Не вдалося розібрати NVS: {0}', e), "err")
            return
        st = {}
        for p in pages:
            st[p["state"]] = st.get(p["state"], 0) + 1
        bad = sum(1 for e in self.nvs_entries if not e.crc_ok)
        self.nvs_info.setText(_TF('NVS ({0}): {1} записів · сторінки: ', src, len(self.nvs_entries))
                              + ", ".join(f"{k} {v}" for k, v in st.items())
                              + (_TF(' · ⚠ з помилкою CRC: {0}', bad) if bad else ""))
        self._nvs_fill()

    def _nvs_fill(self, *_):
        q = self.nvs_filter.text().strip().lower()
        rows = [e for e in self.nvs_entries
                if not q or q in e.namespace.lower() or q in e.key.lower() or q in e.value_text.lower()]
        self.nvs_tbl.setRowCount(len(rows))
        for r, e in enumerate(rows):
            for c, v in enumerate((e.namespace, e.key, e.type, e.value_text, "✔" if e.crc_ok else "✖")):
                self.nvs_tbl.setItem(r, c, _it(v, kind_color("err") if (c == 4 and not e.crc_ok) else None))

    def nvs_export(self):
        path, _ = QFileDialog.getSaveFileName(self, _T("Експорт NVS"), "nvs.csv", "CSV (*.csv)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(x.nvs_to_csv(self.nvs_entries))

    def nvs_generate(self):
        src, _ = QFileDialog.getOpenFileName(self, _T("CSV для NVS"), "", "CSV (*.csv)")
        if not src:
            return
        size = self._nvs_part(self.parts).size if self.parts else 0x6000
        try:
            with open(src, encoding="utf-8") as f:
                data = x.generate_nvs(f.read(), size)
        except Exception as e:
            QMessageBox.warning(self, "NVS", _TF('Помилка генерації: {0}', e))
            return
        dst, _ = QFileDialog.getSaveFileName(self, _T("Зберегти образ NVS"), os.path.splitext(src)[0] + ".bin",
                                             _T("Бінарник (*.bin)"))
        if dst:
            with open(dst, "wb") as f:
                f.write(data)
            self._nvs_show(data, os.path.basename(dst))

    def nvs_write(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Образ NVS для запису"), "", _T("Бінарник (*.bin)"))
        if not path:
            return
        with open(path, "rb") as f:
            data = f.read()
        p = self._nvs_part(self.parts)
        if len(data) > p.size:
            QMessageBox.warning(self, "NVS", _TF('Образ ({0} Б) більший за розділ ({1} Б).', len(data), p.size))
            return
        if QMessageBox.question(self, _T("Записати NVS?"), _TF('Записати {0} у розділ «{1}» (0x{2:X})? Поточні налаштування буде замінено.', os.path.basename(path), p.name, p.offset)) \
                == QMessageBox.StandardButton.Yes:
            self._write_region(_T("Запис NVS"), p.offset, data, "nvs_new.bin")

    # ============================== eFuse ==============================
    def _build_efuse(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(self._btn(FIF.DOWNLOAD, _T("Прочитати eFuse"), self.efuse_read, True, True))
        self.ef_filter = LineEdit()
        self.ef_filter.setPlaceholderText(_T("Фільтр за назвою або описом"))
        self.ef_filter.textChanged.connect(self._ef_fill)
        bar.addWidget(self.ef_filter, 1)
        bar.addWidget(self._btn(FIF.COPY, _T("Копіювати все"), self._ef_copy))
        lay.addLayout(bar)
        self.ef_verdict = QHBoxLayout()
        self.ef_verdict.setSpacing(6)
        lay.addLayout(self.ef_verdict)
        note = CaptionLabel(_T("Лише читання. Запис eFuse незворотний (зокрема вмикання шифрування і Secure Boot), тому "
                      "програма його не робить — для цього є espefuse у терміналі."))
        note.setWordWrap(True)
        set_secondary(note)
        lay.addWidget(note)
        self.ef_tree = QTreeWidget()
        self.ef_tree.setHeaderLabels([_T("Назва"), _T("Значення"), "R/W", _T("Опис")])
        self.ef_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.ef_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.ef_tree.header().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.ef_tree, 1)
        self.ef_groups = []
        return w

    def efuse_read(self):
        port = self._port()
        path = _tmp("efuse.json")
        chip = self.page.chip_combo.currentText()
        args = ["--chip", chip, "-p", port, "--before", self.page.before.currentData(),
                "summary", "--format", "json", "--file", path]

        def work(job):
            from .esp32 import run_espefuse
            run_espefuse(job, args)
            with open(path, encoding="utf-8") as f:
                return f.read()

        def ok(text):
            try:
                self.ef_groups = x.parse_efuse_json(text)
            except ValueError as e:
                self.page.log.log(_TF('Не вдалося розібрати eFuse: {0}', e), "err")
                return
            _clear(self.ef_verdict)
            for lvl, t in x.efuse_warnings(self.ef_groups):
                self.ef_verdict.addWidget(StatusBadge(t, lvl))
            self.ef_verdict.addStretch(1)
            self._ef_fill()
        self.page._start(_T("Читання eFuse"), work, port, on_ok=ok)

    def _ef_fill(self, *_):
        q = self.ef_filter.text().strip().lower()
        self.ef_tree.clear()
        for cat, items in self.ef_groups:
            rows = [i for i in items if not q or q in i[0].lower() or q in i[3].lower()]
            if not rows:
                continue
            top = QTreeWidgetItem([f"{cat} ({len(rows)})"])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            for name, val, rw, desc, _block in rows:
                it = QTreeWidgetItem([name, val, rw, desc])
                it.setFont(1, mono_font(10))
                if name in x.EFUSE_IMPORTANT:
                    it.setForeground(0, QColor(kind_color("info")))
                top.addChild(it)
            self.ef_tree.addTopLevelItem(top)
            top.setExpanded(bool(q) or cat in ("security", "identity", "flash"))

    def _ef_copy(self):
        lines = []
        for cat, items in self.ef_groups:
            lines.append(f"[{cat}]")
            lines += [f"{n} = {v}  ({rw})  {d}" for n, v, rw, d, _ in items]
        copy_text("\n".join(lines))

    # ============================== core dump ==============================
    def _build_core(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 10, 0, 0)
        row = QHBoxLayout()
        self.core_elf = LineEdit()
        self.core_elf.setPlaceholderText(_T("ELF прошивки (build/*.elf або .pio/build/<env>/firmware.elf) — "
                                         "для назв функцій і рядків"))
        self.core_elf.setText(settings.get("esp_core_elf") or "")
        self.core_elf.textChanged.connect(lambda t: settings.put(esp_core_elf=t))
        row.addWidget(self.core_elf, 1)
        row.addWidget(self._btn(FIF.FOLDER, "", self._core_pick_elf, tip=_T("Обрати ELF")))
        lay.addLayout(row)
        bar = QHBoxLayout()
        bar.addWidget(self._btn(FIF.DOWNLOAD, _T("Прочитати з плати"), self.core_read, True, True,
                                _T("Прочитати розділ coredump (потрібен CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH)")))
        bar.addWidget(self._btn(FIF.FOLDER, _T("Файл дампа…"), self.core_open))
        bar.addWidget(self._btn(FIF.COPY, _T("Вставити з логу UART…"), self.core_paste,
                                tip=_T("Блок між CORE DUMP START і CORE DUMP END (режим ESP_COREDUMP_ENABLE_TO_UART)")))
        bar.addStretch(1)
        bar.addWidget(self._btn(FIF.ERASE_TOOL, _T("Стерти розділ coredump"), self.core_erase, device=True))
        lay.addLayout(bar)
        self.core_chips = QHBoxLayout()
        self.core_chips.setSpacing(6)
        lay.addLayout(self.core_chips)
        self.core_panic = QLabel("")
        self.core_panic.setWordWrap(True)
        self.core_panic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.core_panic)
        self.core_tbl = _tbl(["", _T("Задача"), _T("PC → функція"), _T("Повернення → функція"), "SP"], stretch=2)
        self.core_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.core_tbl.setWordWrap(True)
        lay.addWidget(self.core_tbl, 1)
        self.core_hint = CaptionLabel(_T("Без gdb показуються PC і адреса повернення кожної задачі. Повний backtrace — "
                                "`idf.py coredump-info` з ESP-IDF."))
        set_secondary(self.core_hint)
        self.core_hint.setWordWrap(True)
        lay.addWidget(self.core_hint)
        return w

    def _core_pick_elf(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("ELF прошивки"), os.path.dirname(self.core_elf.text()),
                                              _T("ELF (*.elf);;Усі (*)"))
        if path:
            self.core_elf.setText(path)

    def _elf(self):
        p = self.core_elf.text().strip()
        return p if p and os.path.isfile(p) else None

    def core_read(self):
        def got_pt(parts):
            p = x.find(parts, 0x01, 0x03)
            if not p:
                self.page.log.log(_T("У таблиці розділів немає розділу coredump — увімкніть у menuconfig "
                                  "Core dump → Flash і додайте розділ (data, coredump, 64K)"), "warn")
                return
            self._core_part = p
            self._read_region(_T("Читання core dump"), p.offset, p.size, lambda d: self._core_show(d, _T("з плати")),
                              "coredump.bin")
        if self.parts:
            got_pt(self.parts)
        else:
            self.pt_read(then=got_pt)

    def core_open(self):
        path, _ = QFileDialog.getOpenFileName(self, "Core dump", "", _T("Дамп (*.bin *.b64 *.txt *.log);;Усі (*)"))
        if not path:
            return
        with open(path, "rb") as f:
            data = f.read()
        if x.CORE_START.encode() in data:
            data = x.extract_b64_from_log(data.decode("utf-8", "replace"))
        self._core_show(data, os.path.basename(path))

    def core_paste(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(_T("Core dump з логу UART"))
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(_T("Вставте лог разом з рядками «CORE DUMP START» і «CORE DUMP END»:")))
        ed = QPlainTextEdit()
        ed.setFont(mono_font(9))
        ed.setMinimumSize(640, 360)
        lay.addWidget(ed)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        data = x.extract_b64_from_log(ed.toPlainText())
        if not data:
            QMessageBox.warning(self, "Core dump", _T("Не знайдено блок CORE DUMP START … CORE DUMP END."))
            return
        self._core_show(data, _T("з логу UART"))

    def _core_show(self, data, src):
        _clear(self.core_chips)
        self.core_tbl.setRowCount(0)
        self.core_panic.setText("")
        try:
            info = x.decode_coredump(data, self._elf())
        except Exception as e:
            kind = "info" if x.is_empty_flash(data) else "err"
            self.core_chips.addWidget(StatusBadge(str(e), kind))
            self.core_chips.addStretch(1)
            return
        self.core_chips.addWidget(StatusBadge(_TF('Дамп {0} · формат {1} · {2}', src, info.version, info.arch), "info"))
        if info.cause:
            self.core_chips.addWidget(StatusBadge(_TF('Причина: {0}', info.cause), "err"))
        if info.excvaddr:
            self.core_chips.addWidget(StatusBadge(_TF('Адреса збою 0x{0:08X}', info.excvaddr), "warn"))
        if info.sha_mismatch:
            self.core_chips.addWidget(StatusBadge(_T("ELF не від цієї прошивки — назви функцій можуть бути хибні"), "warn"))
        self.core_chips.addStretch(1)
        self.core_panic.setText(info.panic)
        sym = None
        elf = self._elf()
        if elf:
            try:
                from serial_tools.crash import Symbolizer
                sym = Symbolizer(elf)
            except Exception as e:
                self.page.log.log(_TF('ELF не прочитано: {0}', e), "warn")
        res = sym.lookup_many([a for t in info.tasks for a in (t.pc, t.ret) if a]) if sym else {}

        def where(a):
            if not a:
                return "—"
            r = res.get(a) or {}
            loc = f"{r.get('func') or '??'}"
            if r.get("file"):
                loc += f"  ({os.path.basename(r['file'])}:{r.get('line') or '?'})"
            return f"0x{a:08X}  {loc}" if sym else f"0x{a:08X}"
        self.core_tbl.setRowCount(len(info.tasks))
        for r, t in enumerate(info.tasks):
            vals = ("★" if t.crashed else "", (t.name or f"0x{t.tcb:X}") + (f"  ⚠ {t.status}" if t.status else ""),
                    where(t.pc), where(t.ret), f"0x{t.sp:08X}")
            for c, v in enumerate(vals):
                self.core_tbl.setItem(r, c, _it(v, kind_color("err") if t.crashed else None))
        self.core_tbl.resizeRowsToContents()
        if sym:
            sym.close()

    def core_erase(self):
        p = getattr(self, "_core_part", None) or (x.find(self.parts, 0x01, 0x03) if self.parts else None)
        if not p:
            QMessageBox.information(self, "Core dump", _T("Спершу прочитайте таблицю розділів або дамп з плати."))
            return
        if QMessageBox.question(self, _T("Стерти core dump?"), _TF('Стерти розділ «{0}» (0x{1:X}, {2})?', p.name, p.offset, x.fmt_size(p.size))) != QMessageBox.StandardButton.Yes:
            return
        port = self._port()
        args = self.page._base_args(port) + ["erase-region", hex(p.offset), hex(p.size)]

        def work(job):
            from .esp32 import run_esptool
            run_esptool(job, args)
        self.page._start(_T("Стирання core dump"), work, port)
