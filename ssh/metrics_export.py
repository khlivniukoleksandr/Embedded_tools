"""Діалог «Звіт по метриках»: вибір пристроїв, період (спільний або окремий для кожного), PDF / Excel."""
from core.i18n import _T, _TF
import os
import time

from PyQt6.QtCore import QDateTime, QThread, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QAbstractItemView, QDateTimeEdit, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
                             QLabel, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QTableWidget,
                             QVBoxLayout, QWidget, QSplitter)
from qfluentwidgets import CheckBox, ComboBox, LineEdit, PrimaryPushButton, PushButton, SpinBox, SubtitleLabel

from core.app_settings import settings
from . import metrics_report as mr

PRESETS = [(_T("Остання година"), 3600), (_T("6 годин"), 6 * 3600), (_T("24 години"), 86400), (_T("3 доби"), 3 * 86400),
           (_T("7 днів"), 7 * 86400), (_T("30 днів"), 30 * 86400), (_T("Уся доступна історія"), -1), (_T("Свій період…"), 0)]


def _dt_edit(ts):
    e = QDateTimeEdit(QDateTime.fromSecsSinceEpoch(int(ts)))
    e.setCalendarPopup(True)
    e.setDisplayFormat("dd.MM.yyyy HH:mm")
    return e


class _ReportThread(QThread):
    progress = pyqtSignal(int, str)
    done = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, store, items, meta, outputs, opts):
        super().__init__()
        self.store, self.items, self.meta, self.outputs, self.opts = store, items, meta, outputs, opts

    def run(self):
        try:
            data = mr.collect(self.store, self.items, self.meta, progress=self.progress.emit)
            made = []
            for kind, path in self.outputs:
                if kind == "xlsx":
                    mr.export_xlsx(data, path, self.opts, progress=self.progress.emit)
                else:
                    mr.export_pdf(data, path, self.opts, progress=self.progress.emit)
                made.append(path)
            self.done.emit(made)
        except PermissionError as e:
            self.failed.emit(_TF('Не вдалося записати файл (можливо, він відкритий в Excel / переглядачі PDF):\n{0}', e))
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


class MetricsExportDialog(QDialog):
    def __init__(self, store, sessions_file, preselect=None, period=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.meta = mr.read_profiles_meta(sessions_file)
        self.thread = None
        self.setWindowTitle(_T("Звіт по метриках — PDF / Excel"))
        self.resize(1080, 680)
        root = QVBoxLayout(self)
        root.addWidget(SubtitleLabel(_T("📄 Звіт по метриках пристроїв")))
        hint = QLabel(_T("Оберіть пристрої та період — буде сформовано документ зі зведенням, оцінкою стану, статистикою, "
                      "графіками й подіями для кожного пристрою."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        root.addWidget(hint)

        split = QSplitter(Qt.Orientation.Horizontal)
        # ------------------------- пристрої -------------------------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        r = QHBoxLayout()
        self.search = LineEdit()
        self.search.setPlaceholderText(_T("🔎 Пошук пристрою…"))
        self.search.textChanged.connect(self._filter)
        r.addWidget(self.search, 1)
        self.group = ComboBox()
        groups = sorted({m.get("group") or "" for m in self.meta.values()} - {""})
        self.group.addItems([_T("Усі групи")] + groups)
        self.group.currentIndexChanged.connect(self._filter)
        r.addWidget(self.group)
        ll.addLayout(r)
        r = QHBoxLayout()
        b_all = PushButton(_T("Обрати всі видимі"))
        b_all.clicked.connect(lambda: self._check_visible(True))
        b_none = PushButton(_T("Зняти всі"))
        b_none.clicked.connect(lambda: self._check_visible(False))
        b_data = PushButton(_T("Лише з даними"))
        b_data.setToolTip(_T("Обрати пристрої, для яких є вимірювання за обраний період"))
        b_data.clicked.connect(self._check_with_data)
        for b in (b_all, b_none, b_data):
            r.addWidget(b)
        ll.addLayout(r)
        self.devs = QListWidget()
        self.devs.itemChanged.connect(self._on_dev_changed)
        ll.addWidget(self.devs, 1)
        self.sel_lbl = QLabel("")
        self.sel_lbl.setStyleSheet("color: gray;")
        ll.addWidget(self.sel_lbl)
        split.addWidget(left)

        # ------------------------- період і формат -------------------------
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        r = QHBoxLayout()
        r.addWidget(QLabel(_T("Період:")))
        self.preset = ComboBox()
        self.preset.addItems([p[0] for p in PRESETS])
        self.preset.setCurrentIndex(2)
        self.preset.currentIndexChanged.connect(self._on_preset)
        r.addWidget(self.preset)
        now = time.time()
        self.from_edit = _dt_edit(now - 86400)
        self.to_edit = _dt_edit(now)
        r.addWidget(QLabel(_T("з")))
        r.addWidget(self.from_edit)
        r.addWidget(QLabel(_T("по")))
        r.addWidget(self.to_edit)
        r.addStretch(1)
        rl.addLayout(r)
        for e in (self.from_edit, self.to_edit):
            e.dateTimeChanged.connect(self._on_manual_dt)
        self.chk_each = CheckBox(_T("Окремий період для кожного пристрою"))
        self.chk_each.toggled.connect(self._on_each)
        rl.addWidget(self.chk_each)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([_T("Пристрій"), _T("З"), _T("По"), _T("Є дані")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEnabled(False)
        rl.addWidget(self.table, 1)
        r = QHBoxLayout()
        self.b_apply_all = PushButton(_T("↧ Застосувати спільний період до всіх рядків"))
        self.b_apply_all.clicked.connect(self._apply_common_to_rows)
        self.b_apply_all.setEnabled(False)
        r.addWidget(self.b_apply_all)
        r.addStretch(1)
        rl.addLayout(r)

        fmt = QHBoxLayout()
        fmts = settings.get("report_formats") or ["pdf", "xlsx"]
        self.chk_pdf = CheckBox(_T("PDF (для читання / друку)"))
        self.chk_pdf.setChecked("pdf" in fmts)
        self.chk_xlsx = CheckBox(_T("Excel .xlsx (таблиці + діаграми)"))
        self.chk_xlsx.setChecked("xlsx" in fmts)
        fmt.addWidget(self.chk_pdf)
        fmt.addWidget(self.chk_xlsx)
        fmt.addStretch(1)
        rl.addLayout(fmt)
        opt = QHBoxLayout()
        self.chk_charts = CheckBox(_T("Графіки"))
        self.chk_charts.setChecked(True)
        self.chk_events = CheckBox(_T("Події"))
        self.chk_events.setChecked(True)
        self.chk_raw = CheckBox(_T("Сирі вимірювання (Excel)"))
        self.chk_raw.setToolTip(_T("Окремий аркуш з усіма вимірюваннями — може бути великим"))
        self.max_ev = SpinBox()
        self.max_ev.setRange(10, 1000)
        self.max_ev.setValue(60)
        for w in (self.chk_charts, self.chk_events, self.chk_raw):
            opt.addWidget(w)
        opt.addWidget(QLabel(_T("подій у PDF на пристрій:")))
        opt.addWidget(self.max_ev)
        opt.addStretch(1)
        rl.addLayout(opt)
        out = QHBoxLayout()
        self.dir_edit = LineEdit()
        docs = os.path.expanduser("~/Documents")
        self.dir_edit.setText(settings.get("report_dir") or (docs if os.path.isdir(docs) else os.path.expanduser("~")))
        out.addWidget(QLabel(_T("Папка:")))
        out.addWidget(self.dir_edit, 2)
        b = PushButton("📂")
        b.clicked.connect(self._pick_dir)
        out.addWidget(b)
        out.addWidget(QLabel(_T("Назва:")))
        self.name_edit = LineEdit()
        self.name_edit.setText(time.strftime("metrics_report_%Y%m%d_%H%M"))
        out.addWidget(self.name_edit, 1)
        rl.addLayout(out)
        self.chk_open = CheckBox(_T("Відкрити після створення"))
        self.chk_open.setChecked(True)
        rl.addWidget(self.chk_open)
        split.addWidget(right)
        split.setSizes([360, 700])
        root.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("")
        bottom.addWidget(self.progress, 1)
        self.btn_go = PrimaryPushButton(_T("📄 Сформувати звіт"))
        self.btn_go.clicked.connect(self.generate)
        bottom.addWidget(self.btn_go)
        b_close = PushButton(_T("Закрити"))
        b_close.clicked.connect(self.reject)
        bottom.addWidget(b_close)
        root.addLayout(bottom)

        self._fill_devices(preselect or [])
        if period:
            self.preset.setCurrentIndex(len(PRESETS) - 1)
            self.from_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(period[0])))
            self.to_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(period[1])))
        else:
            self._on_preset()

    # ------------------------- пристрої -------------------------
    def _fill_devices(self, preselect):
        names = sorted(set(self.store.devices()) | set(self.meta), key=str.lower)
        self.devs.blockSignals(True)
        self._spans = {}
        for n in names:
            first, last, cnt = self.store.span(n)
            self._spans[n] = (first, last, cnt)
            m = self.meta.get(n, {})
            sub = []
            if m.get("group"):
                sub.append(m["group"])
            sub.append(_TF('{0} вимір.', cnt) if cnt else _T("немає даних"))
            if cnt:
                sub.append(f"{time.strftime('%d.%m %H:%M', time.localtime(first))} – "
                           f"{time.strftime('%d.%m %H:%M', time.localtime(last))}")
            it = QListWidgetItem(f"{n}\n    {' · '.join(sub)}")
            it.setData(Qt.ItemDataRole.UserRole, n)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if n in preselect else Qt.CheckState.Unchecked)
            if not cnt:
                it.setForeground(Qt.GlobalColor.gray)
            self.devs.addItem(it)
        self.devs.blockSignals(False)
        self._on_dev_changed()

    def _filter(self, *_):
        q = self.search.text().strip().lower()
        g = self.group.currentText() if self.group.currentIndex() > 0 else None
        for i in range(self.devs.count()):
            it = self.devs.item(i)
            n = it.data(Qt.ItemDataRole.UserRole)
            ok = (not q or q in it.text().lower()) and (g is None or self.meta.get(n, {}).get("group") == g)
            it.setHidden(not ok)

    def _check_visible(self, on):
        self.devs.blockSignals(True)
        for i in range(self.devs.count()):
            it = self.devs.item(i)
            if not it.isHidden():
                it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.devs.blockSignals(False)
        self._on_dev_changed()

    def _check_with_data(self):
        t0, t1 = self._common_period()
        self.devs.blockSignals(True)
        for i in range(self.devs.count()):
            it = self.devs.item(i)
            first, last, cnt = self._spans.get(it.data(Qt.ItemDataRole.UserRole), (None, None, 0))
            has = bool(cnt) and last >= t0 and first <= t1
            it.setCheckState(Qt.CheckState.Checked if has and not it.isHidden() else Qt.CheckState.Unchecked)
        self.devs.blockSignals(False)
        self._on_dev_changed()

    def selected(self):
        return [self.devs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.devs.count())
                if self.devs.item(i).checkState() == Qt.CheckState.Checked]

    def _on_dev_changed(self, *_):
        sel = self.selected()
        self.sel_lbl.setText(_TF('Обрано: {0}', len(sel)))
        self._rebuild_table()

    # ------------------------- період -------------------------
    def _common_period(self):
        idx = self.preset.currentIndex()
        span = PRESETS[idx][1]
        now = time.time()
        if span > 0:
            return now - span, now
        if span == -1:
            firsts = [s[0] for s in self._spans.values() if s[2]]
            return (min(firsts) if firsts else now - 86400), now
        return float(self.from_edit.dateTime().toSecsSinceEpoch()), float(self.to_edit.dateTime().toSecsSinceEpoch())

    def _on_preset(self, *_):
        custom = PRESETS[self.preset.currentIndex()][1] == 0
        t0, t1 = self._common_period()
        if not custom:
            for e, v in ((self.from_edit, t0), (self.to_edit, t1)):
                e.blockSignals(True)
                e.setDateTime(QDateTime.fromSecsSinceEpoch(int(v)))
                e.blockSignals(False)
        if not self.chk_each.isChecked():
            self._rebuild_table()

    def _on_manual_dt(self, *_):
        if PRESETS[self.preset.currentIndex()][1] != 0:
            self.preset.blockSignals(True)
            self.preset.setCurrentIndex(len(PRESETS) - 1)
            self.preset.blockSignals(False)
        if not self.chk_each.isChecked():
            self._rebuild_table()

    def _on_each(self, on):
        self.table.setEnabled(on)
        self.b_apply_all.setEnabled(on)
        if not on:
            self._rebuild_table()

    def _apply_common_to_rows(self):
        t0, t1 = self._common_period()
        for r in range(self.table.rowCount()):
            self.table.cellWidget(r, 1).setDateTime(QDateTime.fromSecsSinceEpoch(int(t0)))
            self.table.cellWidget(r, 2).setDateTime(QDateTime.fromSecsSinceEpoch(int(t1)))

    def _rebuild_table(self):
        keep = {}
        for r in range(self.table.rowCount()):
            n = self.table.item(r, 0).text()
            keep[n] = (self.table.cellWidget(r, 1).dateTime(), self.table.cellWidget(r, 2).dateTime())
        sel = self.selected()
        t0, t1 = self._common_period()
        self.table.setRowCount(len(sel))
        from PyQt6.QtWidgets import QTableWidgetItem
        for r, n in enumerate(sel):
            self.table.setItem(r, 0, QTableWidgetItem(n))
            a, b = (keep[n] if (n in keep and self.chk_each.isChecked())
                    else (QDateTime.fromSecsSinceEpoch(int(t0)), QDateTime.fromSecsSinceEpoch(int(t1))))
            ea, eb = _dt_edit(0), _dt_edit(0)
            ea.setDateTime(a)
            eb.setDateTime(b)
            self.table.setCellWidget(r, 1, ea)
            self.table.setCellWidget(r, 2, eb)
            first, last, cnt = self._spans.get(n, (None, None, 0))
            txt = (f"{time.strftime('%d.%m %H:%M', time.localtime(first))} – "
                   f"{time.strftime('%d.%m %H:%M', time.localtime(last))}") if cnt else _T("немає")
            self.table.setItem(r, 3, QTableWidgetItem(txt))

    def items(self):
        out = []
        for r in range(self.table.rowCount()):
            n = self.table.item(r, 0).text()
            if self.chk_each.isChecked():
                a = float(self.table.cellWidget(r, 1).dateTime().toSecsSinceEpoch())
                b = float(self.table.cellWidget(r, 2).dateTime().toSecsSinceEpoch())
            else:
                a, b = self._common_period()
            out.append(mr.ReportItem(n, a, b))
        return out

    # ------------------------- генерація -------------------------
    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, _T("Папка для звіту"), self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def generate(self):
        items = self.items()
        if not items:
            QMessageBox.information(self, _T("Звіт"), _T("Оберіть хоча б один пристрій."))
            return
        bad = [it.device for it in items if it.t1 <= it.t0]
        if bad:
            QMessageBox.warning(self, _T("Період"), _T("Кінець періоду раніше за початок: ") + ", ".join(bad))
            return
        if not (self.chk_pdf.isChecked() or self.chk_xlsx.isChecked()):
            QMessageBox.information(self, _T("Звіт"), _T("Оберіть формат: PDF та/або Excel."))
            return
        folder = self.dir_edit.text().strip() or os.path.expanduser("~")
        if not os.path.isdir(folder):
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as e:
                QMessageBox.warning(self, _T("Папка"), str(e))
                return
        base = self.name_edit.text().strip() or "metrics_report"
        base = "".join(c for c in base if c not in '<>:"/\\|?*')
        outputs = []
        if self.chk_pdf.isChecked():
            outputs.append(("pdf", os.path.join(folder, base + ".pdf")))
        if self.chk_xlsx.isChecked():
            outputs.append(("xlsx", os.path.join(folder, base + ".xlsx")))
        settings.put(report_dir=folder, report_formats=[k for k, _ in outputs])
        opts = {"charts": self.chk_charts.isChecked(), "events": self.chk_events.isChecked(),
                "raw": self.chk_raw.isChecked(), "max_events": self.max_ev.value()}
        self.btn_go.setEnabled(False)
        self.progress.setValue(0)
        self.thread = _ReportThread(self.store, items, self.meta, outputs, opts)
        self.thread.progress.connect(lambda v, t: (self.progress.setValue(v), self.progress.setFormat(f"%p%  {t}")))
        self.thread.done.connect(self._done)
        self.thread.failed.connect(self._failed)
        self.thread.start()

    def _done(self, paths):
        self.btn_go.setEnabled(True)
        self.progress.setValue(100)
        self.progress.setFormat(_T("Готово"))
        if self.chk_open.isChecked():
            for p in paths:
                QDesktopServices.openUrl(QUrl.fromLocalFile(p))
        QMessageBox.information(self, _T("Звіт готовий"), _T("Створено:\n") + "\n".join(paths))
        self.name_edit.setText(time.strftime("metrics_report_%Y%m%d_%H%M%S"))

    def _failed(self, msg):
        self.btn_go.setEnabled(True)
        self.progress.setFormat(_T("Помилка"))
        QMessageBox.critical(self, _T("Звіт"), msg)

    def reject(self):
        if self.thread and self.thread.isRunning():
            self.thread.wait(10000)
        super().reject()
