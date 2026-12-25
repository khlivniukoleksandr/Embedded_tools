"""Вкладка «Збої» Serial-монітора: список падінь, розшифрований бектрейс, вибір ELF, вставка логу вручну."""
from core.i18n import _T, _TF
import os
import threading
import time
from . import timefmt

from PyQt6.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
                             QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QSplitter,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import CaptionLabel, CheckBox, EditableComboBox, PushButton, StrongBodyLabel
from qfluentwidgets import FluentIcon as FIF
from core.ui import Chip, copy_text, kind_color, mono_font, set_secondary

from core.app_settings import settings
from .crash import (KIND_NAME, CrashDetector, CrashReport, Symbolizer, decode, format_frame, guess_elf_near,
                    report_markdown)


class _Bridge(QObject):
    done = pyqtSignal(object, object)       # report, error-text
    sym_ready = pyqtSignal(object, object)  # symbolizer, error


class CrashPanel(QWidget):
    decoded = pyqtSignal(object)            # CrashReport — монітор виводить розшифровку в термінал
    count_changed = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.detector = CrashDetector()
        self.reports = []
        self.sym = None
        self._sym_loading = False
        self._queue = []
        self.bridge = _Bridge()
        self.bridge.done.connect(self._on_decoded)
        self.bridge.sym_ready.connect(self._on_sym)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(QLabel(_T("ELF прошивки:")))
        self.elf = EditableComboBox()
        self.elf.setPlaceholderText(_T("firmware.elf / project.elf / *.ino.elf — щоб бачити функції й рядки коду"))
        recent = [p for p in settings.get("serial_elf_recent") or [] if p]
        self.elf.addItems(recent)
        self.elf.setText(settings.get("serial_elf") or "")
        self.elf.setMinimumWidth(420)
        top.addWidget(self.elf, 1)
        b = PushButton(FIF.FOLDER, _T("Обрати…"))
        b.clicked.connect(self._pick)
        top.addWidget(b)
        b = PushButton(FIF.SEARCH, _T("Знайти"))
        b.setToolTip(_T("Шукати ELF поруч із прошивкою, обраною на сторінках ESP32 / STM32"))
        b.clicked.connect(self._auto_find)
        top.addWidget(b)
        self.chip = Chip(_T("ELF не обрано"), "dim")
        top.addWidget(self.chip)
        lay.addLayout(top)
        bar = QHBoxLayout()
        self.chk_term = CheckBox(_T("Показувати розшифровку в терміналі"))
        self.chk_term.setChecked(bool(settings.get("serial_crash_decode")))
        self.chk_term.toggled.connect(lambda v: settings.put(serial_crash_decode=v))
        bar.addWidget(self.chk_term)
        bar.addStretch(1)
        b = PushButton(FIF.COPY, _T("Вставити лог…"))
        b.setToolTip(_T("Розшифрувати падіння зі скопійованого тексту (наприклад, з чужого логу)"))
        b.clicked.connect(self._paste)
        bar.addWidget(b)
        b = PushButton(FIF.DOCUMENT, _T("Копіювати звіт"))
        b.setToolTip(_T("Markdown: причина, бектрейс, лог — для issue / чату"))
        b.clicked.connect(self._copy)
        bar.addWidget(b)
        b = PushButton(FIF.BROOM, _T("Очистити"))
        b.clicked.connect(self.clear)
        bar.addWidget(b)
        lay.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._show)
        split.addWidget(self.list)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.title = StrongBodyLabel(_T("Падінь не виявлено. Коли плата впаде (Guru Meditation, abort, watchdog, HardFault…) — "
                            "звіт з'явиться тут автоматично."))
        self.title.setWordWrap(True)
        rl.addWidget(self.title)
        self.expl = CaptionLabel("")
        self.expl.setWordWrap(True)
        set_secondary(self.expl)
        rl.addWidget(self.expl)
        self.frames = QTableWidget(0, 5)
        self.frames.setHorizontalHeaderLabels(["#", _T("Адреса"), _T("Функція"), _T("Файл : рядок"), _T("Тип")])
        self.frames.verticalHeader().setVisible(False)
        self.frames.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.frames.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hh = self.frames.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.frames.setColumnWidth(2, 260)
        self.frames.setFont(mono_font(9.5))
        self.frames.cellDoubleClicked.connect(self._open_src)
        self.frames.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.frames.customContextMenuRequested.connect(self._frame_menu)
        rl.addWidget(self.frames, 3)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setFont(mono_font(9))
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        rl.addWidget(self.raw, 2)
        split.addWidget(right)
        split.setSizes([260, 900])
        lay.addWidget(split, 1)
        self.elf.currentTextChanged.connect(lambda *_: self._load_sym())
        if self.elf.text().strip():
            self._load_sym()

    # ------------------------------ ELF ------------------------------
    def _pick(self):
        start = os.path.dirname(self.elf.text().strip()) if self.elf.text().strip() else ""
        p, _ = QFileDialog.getOpenFileName(self, _T("ELF-файл прошивки"), start, _T("ELF (*.elf *.out *.axf);;Усі файли (*)"))
        if p:
            self.set_elf(p)

    def set_elf(self, path):
        self.elf.setText(path)
        self._load_sym()

    def _auto_find(self):
        cands = [r.get("path") for r in settings.get("esp_rows") or [] if r.get("path")]
        cands.append(settings.get("stm32_last_file") or "")
        for c in cands:
            e = guess_elf_near(c)
            if e:
                self.set_elf(e)
                return
        QMessageBox.information(self, "ELF", _T("Поруч із прошивками зі сторінок ESP32/STM32 ELF-файл не знайдено.\n\n"
                                             "PlatformIO: .pio/build/<env>/firmware.elf\nESP-IDF: build/<проєкт>.elf\n"
                                             "Arduino IDE 2: Sketch → Export compiled binary → build/…/*.ino.elf\n"
                                             "STM32CubeIDE: Debug/<проєкт>.elf"))

    def _load_sym(self):
        path = self.elf.text().strip()
        if not path:
            self.sym = None
            self.chip.set(_T("ELF не обрано"), "dim")
            return
        if not os.path.isfile(path):
            self.chip.set(_T("файл не знайдено"), "bad")
            return
        if self.sym and self.sym.path == path and self.sym.mtime == os.path.getmtime(path):
            return
        self._sym_loading = True
        self.chip.set(_T("◌ читаю ELF…"), "warn")

        def work():
            try:
                s = Symbolizer(path)
                self.bridge.sym_ready.emit(s, None)
            except Exception as e:
                self.bridge.sym_ready.emit(None, f"{type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True).start()

    def _on_sym(self, sym, err):
        self._sym_loading = False
        if err:
            self.sym = None
            self.chip.set(_T("помилка ELF"), "bad")
            self.chip.setToolTip(err)
            return
        old = self.sym
        self.sym = sym
        if old:
            old.close()
        path = sym.path
        recent = [p for p in settings.get("serial_elf_recent") or [] if p != path]
        recent.insert(0, path)
        settings.put(serial_elf=path, serial_elf_recent=recent[:10])
        tool = os.path.basename(sym.tool) if sym.tool else _T("вбудований розбір DWARF")
        dw = "" if sym.has_dwarf else _T(" · ⚠ без налагоджувальної інформації (лише функції)")
        self.chip.set(_TF('✓ {0} · {1} функцій', sym.machine, sym.n_funcs), "ok")
        self.chip.setToolTip(_TF('{0}\nСимволізатор: {1}{2}\nЗмінено: {3}', path, tool, dw, time.strftime('%Y-%m-%d %H:%M', time.localtime(sym.mtime))))
        # перерозшифрувати те, що вже є
        for r in self.reports:
            self._decode(r)
        for r in self._queue:
            self._decode(r)
        self._queue.clear()

    # ------------------------------ потік рядків ------------------------------
    def feed_line(self, ts, line):
        rep = self.detector.feed(ts, line)
        if rep:
            self._add(rep)

    def idle(self, now):
        rep = self.detector.idle(now)
        if rep:
            self._add(rep)

    def _add(self, rep):
        self.reports.append(rep)
        it = QListWidgetItem(f"{timefmt.hms(rep.ts, ms=False)}  💥 {rep.reason}")
        it.setForeground(QColor(kind_color("err")))
        self.list.addItem(it)
        self.count_changed.emit(len(self.reports))
        if self.sym is None and self.elf.text().strip() and os.path.isfile(self.elf.text().strip()):
            self._load_sym()
        if self._sym_loading:
            self._queue.append(rep)
            decode(rep, None)
        else:
            self._decode(rep)
        if self.list.currentRow() < 0 or self.list.currentRow() == self.list.count() - 2:
            self.list.setCurrentRow(self.list.count() - 1)

    def _decode(self, rep):
        sym = self.sym
        if sym is None:
            decode(rep, None)
            self._on_decoded(rep, None)
            return

        def work():
            try:
                decode(rep, sym)
                self.bridge.done.emit(rep, None)
            except Exception as e:
                self.bridge.done.emit(rep, f"{type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True).start()

    def _on_decoded(self, rep, err):
        if err:
            rep.note = _TF('Помилка розшифровки: {0}', err)
        i = self.reports.index(rep) if rep in self.reports else -1
        if i >= 0 and i == self.list.currentRow():
            self._show(i)
        if rep in self.reports:
            self.decoded.emit(rep)

    # ------------------------------ показ ------------------------------
    def _show(self, row):
        if not 0 <= row < len(self.reports):
            return
        rep = self.reports[row]
        self.title.setText(f"💥 {rep.reason}   ·   {timefmt.hms(rep.ts, ms=False)}")
        ex = rep.explanation()
        if rep.note:
            ex = (ex + "\n" if ex else "") + "⚠ " + rep.note
        if not rep.decoded:
            ex += ("\n" if ex else "") + (_T("ℹ️ Оберіть ELF-файл цієї прошивки, щоб побачити функції й рядки коду.")
                                          if self.sym is None else "")
        self.expl.setText(ex)
        self.frames.setRowCount(len(rep.frames))
        for r, fr in enumerate(rep.frames):
            loc = ""
            if fr.get("file"):
                loc = fr["file"] + (f" : {fr['line']}" if fr.get("line") else "")
            for fr2 in fr.get("inlined") or []:
                loc += f"   ↳ {fr2[0] or '??'} {os.path.basename(fr2[1] or '')}:{fr2[2] or ''}"
            vals = [str(r), f"0x{fr['addr']:08x}", fr.get("func") or "??", loc, KIND_NAME.get(fr["kind"], fr["kind"])]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if fr["kind"] == "pc":
                    it.setForeground(QColor(kind_color("err")))
                elif fr["kind"] == "stack":
                    it.setForeground(QColor(kind_color("dim")))
                self.frames.setItem(r, c, it)
        self.raw.setPlainText(rep.text)

    def _current(self):
        r = self.list.currentRow()
        return self.reports[r] if 0 <= r < len(self.reports) else None

    def _open_src(self, row, _col):
        rep = self._current()
        if not rep or row >= len(rep.frames):
            return
        f = rep.frames[row].get("file")
        if f and os.path.isfile(f):
            QDesktopServices.openUrl(QUrl.fromLocalFile(f))
        elif f:
            QMessageBox.information(self, _T("Джерело"), _TF("Файл не знайдено на цьому комп'ютері:\n{0}", f))

    def _frame_menu(self, pos):
        rep = self._current()
        row = self.frames.rowAt(pos.y())
        if not rep or row < 0 or row >= len(rep.frames):
            return
        fr = rep.frames[row]
        m = QMenu(self)
        m.addAction(_T("📋 Копіювати рядок"), lambda: copy_text(format_frame(row, fr)))
        if fr.get("file"):
            m.addAction(_T("📋 Копіювати шлях:рядок"), lambda: copy_text(f"{fr['file']}:{fr.get('line') or ''}"))
            m.addAction(_T("📂 Відкрити файл"), lambda: self._open_src(row, 0))
        m.exec(self.frames.viewport().mapToGlobal(pos))

    def _copy(self):
        rep = self._current()
        if rep:
            copy_text(report_markdown(rep))

    def _paste(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(_T("Розшифрувати лог падіння"))
        dlg.resize(760, 480)
        l = QVBoxLayout(dlg)
        l.addWidget(QLabel(_T("Вставте текст падіння (Guru Meditation / Backtrace / Exception / HardFault з адресами):")))
        ed = QPlainTextEdit()
        ed.setFont(mono_font(9))
        l.addWidget(ed, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        l.addWidget(bb)
        if not dlg.exec():
            return
        lines = ed.toPlainText().splitlines()
        if not lines:
            return
        det = CrashDetector()
        now = time.time()
        found = []
        for ln in lines:
            r = det.feed(now, ln)
            if r:
                found.append(r)
        r = det.idle(now + 10)
        if r:
            found.append(r)
        if not found:      # без відомих маркерів — усе як один звіт
            rep = CrashReport(now, _T("Вставлений лог"), lines[0])
            rep.lines = lines
            found = [rep]
        for rep in found:
            self._add(rep)

    def clear(self):
        self.reports.clear()
        self.list.clear()
        self.frames.setRowCount(0)
        self.raw.clear()
        self.title.setText(_T("Падінь не виявлено."))
        self.expl.setText("")
        self.count_changed.emit(0)
