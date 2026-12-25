"""Аналіз розміру прошивки з ELF: розділи (Flash/RAM), найбільші функції й змінні, групування за файлами,
порівняння двох збірок."""
from core.i18n import _T, _TF
import os

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QProgressBar,
                             QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qfluentwidgets import ComboBox, LineEdit, PrimaryPushButton, ToolButton
from qfluentwidgets import FluentIcon as FIF
from core.ui import copy_text, human_size, kind_color, mono_font, parse_int, theme_icon

from core.app_settings import settings

# діапазони адрес: (початок, кінець, регіон)
REGIONS = {
    "arm": [(0x08000000, 0x08200000, "flash"), (0x00000000, 0x00100000, "flash"), (0x10000000, 0x10010000, "ram"),
            (0x20000000, 0x20200000, "ram"), (0x24000000, 0x24100000, "ram"), (0x30000000, 0x30050000, "ram")],
    "xtensa": [(0x3F400000, 0x3F800000, "flash"), (0x400D0000, 0x40400000, "flash"), (0x3C000000, 0x3E000000, "flash"),
               (0x42000000, 0x44000000, "flash"), (0x3FF80000, 0x3FF82000, "ram"), (0x3FFAE000, 0x40000000, "ram"),
               (0x40070000, 0x400C2000, "ram"), (0x3FC88000, 0x3FD00000, "ram"), (0x40370000, 0x403E0000, "ram"),
               (0x50000000, 0x50002000, "ram"), (0x600FE000, 0x60100000, "ram")],
    "riscv": [(0x3C000000, 0x3C800000, "flash"), (0x42000000, 0x42800000, "flash"), (0x3FC80000, 0x3FD00000, "ram"),
              (0x40380000, 0x40400000, "ram"), (0x50000000, 0x50002000, "ram"), (0x40800000, 0x40880000, "ram")],
}
PRESETS = [("", _T("— не вказано —"), 0, 0), ("stm32f103c8", "STM32F103C8 (Blue Pill)", 64, 20),
           ("stm32f103cb", "STM32F103CB", 128, 20), ("stm32f401cc", "STM32F401CC", 256, 64),
           ("stm32f411ce", "STM32F411CE (Black Pill)", 512, 128), ("stm32f405rg", "STM32F405RG", 1024, 192),
           ("esp32_app", _T("ESP32 (розділ app 1.25 МБ / DRAM ~180 КБ)"), 1280, 180),
           ("esp32_3m", _T("ESP32 (huge_app 3 МБ)"), 3072, 180), ("esp32c3", _T("ESP32-C3 (app 1.25 МБ / 320 КБ)"), 1280, 320),
           ("atmega328", "ATmega328P (Uno/Nano)", 32, 2), ("rp2040", _T("RP2040 (2 МБ / 264 КБ)"), 2048, 264)]


def _arch(elf):
    m = elf["e_machine"]
    return {"EM_ARM": "arm", "EM_XTENSA": "xtensa", "EM_RISCV": "riscv"}.get(m, "arm")


def _region(arch, addr):
    for a, b, r in REGIONS.get(arch, []):
        if a <= addr < b:
            return r
    return None


def analyze(path, with_files=True, progress=None):
    """→ dict: arch, sections[], symbols[], totals{flash, ram, code, rodata, data, bss}, files{}"""
    from elftools.elf.elffile import ELFFile
    from elftools.elf.sections import SymbolTableSection
    with open(path, "rb") as f:
        elf = ELFFile(f)
        arch = _arch(elf)
        secs = []
        tot = {"flash": 0, "ram": 0, "code": 0, "rodata": 0, "data": 0, "bss": 0}
        sec_by_idx = {}
        for i, s in enumerate(elf.iter_sections()):
            fl = s["sh_flags"]
            if not fl & 0x2 or s["sh_size"] == 0:      # SHF_ALLOC
                continue
            addr, size = s["sh_addr"], s["sh_size"]
            nobits = s["sh_type"] == "SHT_NOBITS"
            ex, wr = bool(fl & 0x4), bool(fl & 0x1)
            kind = "bss" if nobits else "code" if ex else "data" if wr else "rodata"
            reg = _region(arch, addr) or ("ram" if (nobits or wr) else "flash")
            if kind == "data" and reg == "flash":
                kind = "rodata"          # ESP32: .flash.rodata має прапорець W, але лежить у flash
            in_flash = not nobits
            in_ram = reg == "ram"
            if s.name.startswith((".comment", ".debug", ".xt.", ".ARM.attributes")):
                continue
            if in_flash:
                tot["flash"] += size
            if in_ram:
                tot["ram"] += size
            tot[kind] += size
            secs.append({"name": s.name, "addr": addr, "size": size, "kind": kind, "region": reg,
                         "flash": in_flash, "ram": in_ram})
            sec_by_idx[i] = s.name
        # символи
        syms = []
        file_of = {}
        symtab = elf.get_section_by_name(".symtab")
        cur_file = ""
        if isinstance(symtab, SymbolTableSection):
            for sym in symtab.iter_symbols():
                t = sym["st_info"]["type"]
                if t == "STT_FILE":
                    cur_file = sym.name
                    continue
                if t not in ("STT_FUNC", "STT_OBJECT") or sym["st_size"] == 0:
                    continue
                shndx = sym["st_shndx"]
                sec = sec_by_idx.get(shndx) if isinstance(shndx, int) else None
                if sec is None:
                    continue
                addr = sym["st_value"] & ~1 if arch == "arm" and t == "STT_FUNC" else sym["st_value"]
                local = sym["st_info"]["bind"] == "STB_LOCAL"
                syms.append({"name": sym.name, "addr": addr, "size": sym["st_size"], "type": "func" if t == "STT_FUNC" else "var",
                             "section": sec, "file": cur_file if local else "", "local": local})
        syms.sort(key=lambda s: -s["size"])
        # файл/модуль з DWARF для глобальних (через aranges)
        if with_files and elf.has_dwarf_info():
            try:
                dw = elf.get_dwarf_info()
                ar = dw.get_aranges()
                cu_name = {}
                for k, s in enumerate(syms):
                    if s["file"]:
                        continue
                    off = ar.cu_offset_at_addr(s["addr"]) if ar else None
                    if off is None:
                        continue
                    if off not in cu_name:
                        cu = dw.get_CU_at(off)
                        cu_name[off] = os.path.basename(cu.get_top_DIE().attributes["DW_AT_name"].value.decode("utf-8", "replace")) \
                            if "DW_AT_name" in cu.get_top_DIE().attributes else ""
                    s["file"] = cu_name[off]
                    if progress and k % 500 == 0:
                        progress(k, len(syms))
            except Exception:
                pass
        files = {}
        for s in syms:
            key = s["file"] or _T("(невідомо)")
            g = files.setdefault(key, {"code": 0, "data": 0, "n": 0})
            g["code" if s["type"] == "func" else "data"] += s["size"]
            g["n"] += 1
        return {"path": path, "arch": arch, "sections": secs, "symbols": syms, "totals": tot, "files": files}


def diff(a, b):
    """Порівняння двох аналізів за іменами символів → [(name, type, old, new, delta)]."""
    ma = {(s["name"], s["type"]): s["size"] for s in a["symbols"]}
    mb = {(s["name"], s["type"]): s["size"] for s in b["symbols"]}
    out = []
    for k in set(ma) | set(mb):
        o, n = ma.get(k, 0), mb.get(k, 0)
        if o != n:
            out.append((k[0], k[1], o, n, n - o))
    out.sort(key=lambda r: -abs(r[4]))
    return out


# ============================== GUI ==============================
class _Job(QThread):
    done = pyqtSignal(object, object)
    progress = pyqtSignal(int, int)

    def __init__(self, paths):
        super().__init__()
        self.paths = paths

    def run(self):
        try:
            res = [analyze(p, progress=lambda a, b: self.progress.emit(a, b)) for p in self.paths]
            self.done.emit(res, None)
        except Exception as e:
            self.done.emit(None, f"{type(e).__name__}: {e}")


def _num_item(v, fmt=None):
    it = QTableWidgetItem(fmt or f"{v:,}".replace(",", " "))
    it.setData(Qt.ItemDataRole.UserRole, v)
    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return it


class _SortItem(QTableWidgetItem):
    def __lt__(self, other):
        a, b = self.data(Qt.ItemDataRole.UserRole), other.data(Qt.ItemDataRole.UserRole)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


def _ni(v, text=None):
    it = _SortItem(text if text is not None else f"{v:,}".replace(",", " "))
    it.setData(Qt.ItemDataRole.UserRole, v)
    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return it


def _table(cols):
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setFont(mono_font(9.5))
    t.setSortingEnabled(True)
    for i in range(len(cols)):
        t.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
    return t


class ElfSizeTab(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        self.path = LineEdit()
        self.path.setPlaceholderText("firmware.elf (.pio/build/<env>/, build/, CubeIDE Debug/)")
        self.path.setText(settings.get("tools_elf_a") or "")
        r.addWidget(self.path, 1)
        b = ToolButton(FIF.FOLDER)
        b.setToolTip(_T("Обрати файл…"))
        b.clicked.connect(lambda: self._pick(self.path))
        r.addWidget(b)
        self.path_b = LineEdit()
        self.path_b.setPlaceholderText(_T("(необов'язково) друга збірка для порівняння"))
        self.path_b.setText(settings.get("tools_elf_b") or "")
        r.addWidget(self.path_b, 1)
        b = ToolButton(FIF.FOLDER)
        b.setToolTip(_T("Обрати файл…"))
        b.clicked.connect(lambda: self._pick(self.path_b))
        r.addWidget(b)
        self.preset = ComboBox()
        for k, n, fl, ram in PRESETS:
            self.preset.addItem(n, userData=(fl, ram))
        self.preset.setCurrentIndex(max(0, self.preset.findText(settings.get("tools_elf_preset") or "")))
        self.preset.currentIndexChanged.connect(self._summary)
        r.addWidget(self.preset)
        b = PrimaryPushButton(FIF.PIE_SINGLE, _T("Аналізувати"))
        b.clicked.connect(self.run)
        r.addWidget(b)
        lay.addLayout(r)
        self.bars = QHBoxLayout()
        self.flash_bar = QProgressBar()
        self.ram_bar = QProgressBar()
        for t, bar in (("Flash", self.flash_bar), ("RAM", self.ram_bar)):
            self.bars.addWidget(QLabel(t))
            bar.setFormat(_T("%v КБ"))
            bar.setTextVisible(True)
            self.bars.addWidget(bar, 1)
        lay.addLayout(self.bars)
        self.sum = QLabel(_T("Оберіть ELF-файл. Подвійний клік по рядку — скопіювати ім'я."))
        self.sum.setWordWrap(True)
        self.sum.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.sum)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        sym = QWidget()
        sl = QVBoxLayout(sym)
        sl.setContentsMargins(0, 4, 0, 0)
        r = QHBoxLayout()
        self.filter = LineEdit()
        self.filter.setPlaceholderText(_T("🔎 фільтр за іменем / файлом / розділом"))
        self.filter.textChanged.connect(self._fill_symbols)
        r.addWidget(self.filter, 1)
        self.kind = ComboBox()
        for k, n in (("", _T("Усе")), ("func", _T("Функції")), ("var", _T("Змінні")), ("ram", _T("Лише в RAM")), ("flash", _T("Лише у Flash"))):
            self.kind.addItem(n, userData=k)
        self.kind.currentIndexChanged.connect(self._fill_symbols)
        r.addWidget(self.kind)
        sl.addLayout(r)
        self.t_sym = _table([_T("Розмір"), _T("Ім'я"), _T("Тип"), _T("Розділ"), _T("Адреса"), _T("Файл")])
        self.t_sym.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.t_sym.cellDoubleClicked.connect(lambda r_, c: copy_text(self.t_sym.item(r_, 1).text()))
        sl.addWidget(self.t_sym, 1)
        self.tabs.addTab(sym, theme_icon(FIF.TAG), _T("Символи"))
        self.t_sec = _table([_T("Розділ"), _T("Розмір"), _T("Вид"), _T("Регіон"), _T("Адреса"), "Flash", "RAM"])
        self.t_sec.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.t_sec, theme_icon(FIF.LIBRARY), _T("Розділи"))
        self.t_files = _table([_T("Файл / модуль"), _T("Код"), _T("Дані"), _T("Разом"), _T("Символів")])
        self.t_files.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.t_files, theme_icon(FIF.FOLDER), _T("За файлами"))
        self.t_diff = _table([_T("Зміна"), _T("Ім'я"), _T("Тип"), _T("Було"), _T("Стало")])
        self.t_diff.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.t_diff, theme_icon(FIF.SCROLL), _T("Порівняння"))
        lay.addWidget(self.tabs, 1)
        self.res = None
        self.job = None

    def _pick(self, edit):
        start = os.path.dirname(edit.text() or self.path.text())
        p, _ = QFileDialog.getOpenFileName(self, _T("ELF-файл"), start, _T("ELF (*.elf *.out *.axf);;Усі (*)"))
        if p:
            edit.setText(p)

    def open_file(self, path):
        self.path.setText(path)
        self.run()

    def run(self):
        a = self.path.text().strip()
        b = self.path_b.text().strip()
        if not os.path.isfile(a):
            self.sum.setText(_T("⚠ Файл не знайдено"))
            return
        settings.put(tools_elf_a=a, tools_elf_b=b, tools_elf_preset=self.preset.currentText())
        paths = [a] + ([b] if b and os.path.isfile(b) else [])
        self.sum.setText(_T("⏳ Аналіз…"))
        self.job = _Job(paths)
        self.job.done.connect(self._done)
        self.job.progress.connect(lambda i, n: self.sum.setText(_TF('⏳ Визначаю файли символів: {0}/{1}…', i, n)))
        self.job.start()

    def _done(self, res, err):
        if err:
            self.sum.setText(f"⚠ {err}")
            return
        self.res = res
        self._summary()
        self._fill_symbols()
        self._fill_sections()
        self._fill_files()
        self._fill_diff()

    def _summary(self, *_):
        if not self.res:
            return
        a = self.res[0]
        t = a["totals"]
        fl, ram = self.preset.currentData() or (0, 0)
        for bar, used, lim in ((self.flash_bar, t["flash"], fl), (self.ram_bar, t["ram"], ram)):
            kb = round(used / 1024)
            bar.setMaximum(max(lim, kb, 1))
            bar.setValue(kb)
            pct = used / (lim * 1024) * 100 if lim else None
            bar.setFormat(f"{human_size(used)}" + (_TF(' з {0} КБ ({1:.0f}%)', lim, pct) if pct is not None else ""))
            col = kind_color("err" if pct and pct > 95 else "warn" if pct and pct > 80 else "ok")
            bar.setStyleSheet(f"QProgressBar::chunk {{ background: {col}; }}")
        txt = (_TF('<b>{0}</b> ({1}): Flash {2} · RAM (статична) {3} — код {4}, константи {5}, ініц. дані {6}, .bss {7} · символів {8}', os.path.basename(a['path']), a['arch'], human_size(t['flash']), human_size(t['ram']), human_size(t['code']), human_size(t['rodata']), human_size(t['data']), human_size(t['bss']), len(a['symbols'])))
        if len(self.res) > 1:
            b = self.res[1]["totals"]
            df, dr = b["flash"] - t["flash"], b["ram"] - t["ram"]
            txt += _TF('<br>Друга збірка: Flash {0} (<b>{1:+,} Б</b>), RAM {2} (<b>{3:+,} Б</b>)', human_size(b['flash']), df, human_size(b['ram']), dr).replace(",", " ")
        self.sum.setText(txt)

    def _fill_symbols(self, *_):
        if not self.res:
            return
        a = self.res[0]
        q = self.filter.text().strip().lower()
        k = self.kind.currentData()
        ram_secs = {s["name"] for s in a["sections"] if s["ram"]}
        rows = []
        for s in a["symbols"]:
            if k in ("func", "var") and s["type"] != k:
                continue
            if k == "ram" and s["section"] not in ram_secs:
                continue
            if k == "flash" and s["section"] in ram_secs and not s["section"].startswith((".data", ".dram0.data")):
                continue
            if q and q not in s["name"].lower() and q not in s["file"].lower() and q not in s["section"].lower():
                continue
            rows.append(s)
            if len(rows) >= 3000:
                break
        t = self.t_sym
        t.setSortingEnabled(False)
        t.setRowCount(len(rows))
        for i, s in enumerate(rows):
            t.setItem(i, 0, _ni(s["size"]))
            t.setItem(i, 1, QTableWidgetItem(s["name"]))
            t.setItem(i, 2, QTableWidgetItem(_T("функція") if s["type"] == "func" else _T("змінна")))
            t.setItem(i, 3, QTableWidgetItem(s["section"]))
            t.setItem(i, 4, QTableWidgetItem(f"0x{s['addr']:08X}"))
            t.setItem(i, 5, QTableWidgetItem(s["file"]))
        t.setSortingEnabled(True)

    def _fill_sections(self):
        a = self.res[0]
        t = self.t_sec
        t.setSortingEnabled(False)
        t.setRowCount(len(a["sections"]))
        kn = {"code": _T("код"), "rodata": _T("константи"), "data": _T("ініц. дані"), "bss": _T("нулі (.bss)")}
        for i, s in enumerate(sorted(a["sections"], key=lambda s: -s["size"])):
            t.setItem(i, 0, QTableWidgetItem(s["name"]))
            t.setItem(i, 1, _ni(s["size"]))
            t.setItem(i, 2, QTableWidgetItem(kn[s["kind"]]))
            t.setItem(i, 3, QTableWidgetItem(s["region"]))
            t.setItem(i, 4, QTableWidgetItem(f"0x{s['addr']:08X}"))
            t.setItem(i, 5, QTableWidgetItem("✓" if s["flash"] else ""))
            t.setItem(i, 6, QTableWidgetItem("✓" if s["ram"] else ""))
        t.setSortingEnabled(True)

    def _fill_files(self):
        a = self.res[0]
        t = self.t_files
        t.setSortingEnabled(False)
        items = sorted(a["files"].items(), key=lambda kv: -(kv[1]["code"] + kv[1]["data"]))
        t.setRowCount(len(items))
        for i, (f, g) in enumerate(items):
            t.setItem(i, 0, QTableWidgetItem(f))
            t.setItem(i, 1, _ni(g["code"]))
            t.setItem(i, 2, _ni(g["data"]))
            t.setItem(i, 3, _ni(g["code"] + g["data"]))
            t.setItem(i, 4, _ni(g["n"]))
        t.setSortingEnabled(True)

    def _fill_diff(self):
        t = self.t_diff
        t.setSortingEnabled(False)
        if len(self.res) < 2:
            t.setRowCount(0)
            self.tabs.setTabText(3, _T("Порівняння"))
            return
        rows = diff(self.res[0], self.res[1])[:3000]
        t.setRowCount(len(rows))
        for i, (n, ty, o, nw, d) in enumerate(rows):
            it = _ni(d, f"{d:+,}".replace(",", " "))
            it.setForeground(QColor(kind_color("err" if d > 0 else "ok")))
            t.setItem(i, 0, it)
            t.setItem(i, 1, QTableWidgetItem(n))
            t.setItem(i, 2, QTableWidgetItem(_T("функція") if ty == "func" else _T("змінна")))
            t.setItem(i, 3, _ni(o))
            t.setItem(i, 4, _ni(nw))
        t.setSortingEnabled(True)
        self.tabs.setTabText(3, _TF('Порівняння ({0})', len(rows)))


_ = (parse_int, _num_item)
