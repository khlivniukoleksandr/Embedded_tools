"""Вкладки «Логи польотів», «SITL і ROS 2», «Калькулятори»."""
from core.i18n import _T, _TF
import bisect
import os

from PyQt6.QtCore import QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
                             QHeaderView, QLabel, QProgressBar, QScrollArea, QSpinBox, QSplitter, QTableWidget,
                             QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import CaptionLabel, ComboBox, LineEdit, PrimaryPushButton, PushButton, ToolButton
from qfluentwidgets import FluentIcon as FIF
from core.ui import Card, Chip, LogView, copy_text, kind_color, mono_font, set_secondary, theme_changed
from core.theme import RADIUS, color

from core.app_settings import settings
from . import calc
from .widgets import GeoMap, SeriesPlot, SpectrumPlot

SEV = {0: "EMERG", 1: "ALERT", 2: "CRIT", 3: "ERROR", 4: "WARN", 5: "NOTICE", 6: "INFO", 7: "DEBUG"}


# =============================================== Логи ===============================================
class _Loader(QThread):
    done = pyqtSignal(object, str)
    progress = pyqtSignal(float)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        from . import logs
        try:
            self.done.emit(logs.load(self.path, self.progress.emit), "")
        except Exception as e:
            self.done.emit(None, f"{type(e).__name__}: {e}")


# поля, які варто показати одразу (якщо є)
DEFAULT_FIELDS = [("ATT", "Roll"), ("ATT", "DesRoll"), ("BAT", "Volt"), ("CTUN", "Alt"),
                  ("vehicle_attitude", "q[0]"), ("battery_status", "voltage_v"), ("vehicle_local_position", "z"),
                  ("VFR_HUD", "alt"), ("SYS_STATUS", "voltage_battery"), ("CSV", "vbatLatest (V)")]


class LogsTab(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.log = None
        self._loader = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        r = QHBoxLayout()
        b = PrimaryPushButton(FIF.FOLDER, _T("Відкрити лог…"))
        b.clicked.connect(self._open)
        r.addWidget(b)
        self.prog = QProgressBar()
        self.prog.setMaximumWidth(200)
        self.prog.setVisible(False)
        r.addWidget(self.prog)
        self.title = CaptionLabel(_T("ArduPilot .bin · PX4 .ulg · MAVLink .tlog · Betaflight/INAV .bbl/.bfl · CSV"))
        set_secondary(self.title)
        r.addWidget(self.title, 1)
        self.b_fc = PushButton(FIF.DOWNLOAD, _T("З апарата…"))
        self.b_fc.setToolTip(_T("Завантажити лог із SD-картки польотного контролера по MAVLink (ArduPilot / PX4)"))
        self.b_fc.clicked.connect(self._from_vehicle)
        r.addWidget(self.b_fc)
        self.b_fft = PushButton(FIF.MARKET, _T("Спектр (FFT)"))
        self.b_fft.setToolTip(_T("Спектр вібрацій позначених полів на видимому відрізку часу + підказка для notch-фільтра"))
        self.b_fft.clicked.connect(self._spectrum)
        r.addWidget(self.b_fft)
        self.b_csv = PushButton(FIF.DOWNLOAD, _T("CSV вибраних рядів"))
        self.b_csv.clicked.connect(self._export)
        r.addWidget(self.b_csv)
        lay.addLayout(r)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.summary)
        sp = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 6, 0)
        self.search = LineEdit()
        self.search.setPlaceholderText(_T("🔍 фільтр рядів і полів"))
        self.search.textChanged.connect(self._filter)
        ll.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([_T("Ряд / поле"), _T("Точок"), _T("Гц")])
        self.tree.setColumnWidth(0, 210)
        self.tree.itemChanged.connect(self._checked)
        ll.addWidget(self.tree, 1)
        sp.addWidget(left)
        mid = QSplitter(Qt.Orientation.Vertical)
        self.plot = SeriesPlot()
        self.plot.cursor.connect(self._cursor)
        mid.addWidget(self.plot)
        bottom = QTabWidget()
        bottom.setDocumentMode(True)
        self.msgs = QTableWidget(0, 3)
        self.msgs.setHorizontalHeaderLabels([_T("Час, с"), _T("Рівень"), _T("Повідомлення")])
        self.msgs.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.msgs.verticalHeader().setVisible(False)
        self.msgs.cellDoubleClicked.connect(self._jump)
        bottom.addTab(self.msgs, _T("Повідомлення й режими"))
        self.params = QTableWidget(0, 2)
        self.params.setHorizontalHeaderLabels([_T("Параметр"), _T("Значення")])
        self.params.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.params.verticalHeader().setVisible(False)
        self.params.setFont(mono_font())
        bottom.addTab(self.params, _T("Параметри"))
        self.info = QTreeWidget()
        self.info.setHeaderLabels([_T("Ключ"), _T("Значення")])
        bottom.addTab(self.info, _T("Відомості"))
        mid.addWidget(bottom)
        mid.setSizes([420, 220])
        sp.addWidget(mid)
        self.map = GeoMap()
        self.map.follow = False
        sp.addWidget(self.map)
        sp.setSizes([280, 620, 360])
        lay.addWidget(sp, 1)
        self._selected = []

    def _open(self):
        path, _ = QFileDialog.getOpenFileName(self, _T("Лог польоту"), settings.get("drone_log_dir") or "",
                                              _T("Логи польотів (*.bin *.BIN *.ulg *.tlog *.bbl *.bfl *.BFL *.csv);;Усі (*)"))
        if path:
            self.open_path(path)

    def open_path(self, path):
        settings.put(drone_log_dir=os.path.dirname(path))
        self.prog.setVisible(True)
        self.prog.setValue(0)
        self.title.setText(_TF("Читаю {0}…", os.path.basename(path)))
        self._loader = _Loader(path)
        self._loader.progress.connect(lambda f: self.prog.setValue(int(f * 100)))
        self._loader.done.connect(self._loaded)
        self._loader.start()

    def _loaded(self, log, err):
        self.prog.setVisible(False)
        self._loader = None
        if err:
            self.title.setText(_TF("✗ {0}", err))
            self.page.notify.emit(_T("Логи"), err, "err")
            return
        self.log = log
        s = log.summary()
        self.title.setText(f"{os.path.basename(log.path)} · {log.info.get('format', log.kind)}")
        parts = [_TF("<b>Тривалість</b> {0}:{1:02d}", int(s["duration"] // 60), int(s["duration"] % 60)),
                 _TF("<b>Рядів</b> {0}", s["series"])]
        if s.get("distance") is not None:
            parts.append(_TF("<b>Шлях</b> {0:.0f} м", s["distance"]))
        if s.get("max_alt") is not None:
            parts.append(_TF("<b>Макс. висота</b> {0:.1f} м", s["max_alt"]))
        if s.get("min_volt") is not None:
            parts.append(_TF("<b>Мін. напруга</b> {0:.2f} В", s["min_volt"]))
        if s.get("max_curr") is not None:
            parts.append(_TF("<b>Макс. струм</b> {0:.1f} А", s["max_curr"]))
        parts.append(_TF("<b>Помилок</b> <span style='color:{0}'>{1}</span>", kind_color("err") if s["errors"] else kind_color("ok"),
                         s["errors"]))
        if log.modes:
            parts.append(_TF("<b>Режими</b> {0}", " → ".join(dict.fromkeys(m for _t, m in log.modes))))
        self.summary.setText(" · ".join(parts))
        self._fill_tree()
        self._fill_msgs()
        self.params.setRowCount(len(log.params))
        for i, (k, v) in enumerate(sorted(log.params.items())):
            self.params.setItem(i, 0, QTableWidgetItem(k))
            self.params.setItem(i, 1, QTableWidgetItem(f"{v:.6g}" if isinstance(v, float) else str(v)))
        self.info.clear()
        for k, v in sorted(log.info.items()):
            QTreeWidgetItem(self.info, [str(k), str(v)])
        self.map.clear()
        self.map.set_track([(p[1], p[2]) for p in log.track])
        if log.track:
            self.map.home = (log.track[0][1], log.track[0][2])
        self._selected = []
        for name, fld in DEFAULT_FIELDS:
            if name in log.series and fld in log.series[name]["fields"]:
                self._selected.append((name, fld))
        self._selected = self._selected[:3]
        self._sync_checks()
        self._replot()

    def _fill_tree(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        stats = self.log.stats()
        numeric = {}
        for name, fld in self.log.numeric_fields():
            numeric.setdefault(name, []).append(fld)
        for name in sorted(numeric):
            n, hz = stats.get(name, (0, 0))
            top = QTreeWidgetItem(self.tree, [name, str(n), f"{hz:.1f}" if hz else ""])
            for fld in numeric[name]:
                it = QTreeWidgetItem(top, [fld, "", ""])
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Unchecked)
                it.setData(0, Qt.ItemDataRole.UserRole, (name, fld))
        self.tree.blockSignals(False)

    def _sync_checks(self):
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for k in range(top.childCount()):
                ch = top.child(k)
                on = ch.data(0, Qt.ItemDataRole.UserRole) in self._selected
                ch.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                if on:
                    top.setExpanded(True)
        self.tree.blockSignals(False)

    def _filter(self, text):
        q = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            any_child = False
            for k in range(top.childCount()):
                ch = top.child(k)
                hit = not q or q in ch.text(0).lower() or q in top.text(0).lower()
                ch.setHidden(not hit)
                any_child |= hit
            top.setHidden(not any_child)
            if q and any_child:
                top.setExpanded(True)

    def _checked(self, it, _col):
        key = it.data(0, Qt.ItemDataRole.UserRole)
        if not key:
            return
        if it.checkState(0) == Qt.CheckState.Checked:
            if key not in self._selected:
                self._selected.append(key)
        elif key in self._selected:
            self._selected.remove(key)
        self._replot()

    def _replot(self):
        if not self.log:
            return
        series = []
        for name, fld in self._selected[:8]:
            s = self.log.series[name]
            series.append((f"{name}.{fld}", s["t"], s["fields"][fld]))
        events = [(t, m) for t, m in self.log.modes]
        self.plot.set_series(series, events)

    def _fill_msgs(self):
        rows = sorted([(t, SEV.get(lv, str(lv)), txt) for t, lv, txt in self.log.messages] +
                      [(t, "MODE", m) for t, m in self.log.modes] + [(t, "EVENT", e) for t, e in self.log.events if t is not None],
                      key=lambda r: r[0])
        self.msgs.setRowCount(len(rows))
        for i, (t, lv, txt) in enumerate(rows):
            for c, v in enumerate((f"{t:.2f}", lv, txt)):
                it = QTableWidgetItem(v)
                if lv in ("ERROR", "CRIT", "ALERT", "EMERG"):
                    it.setForeground(QColor(kind_color("err")))
                elif lv in ("WARN",):
                    it.setForeground(QColor(kind_color("warn")))
                elif lv == "MODE":
                    it.setForeground(QColor(kind_color("info")))
                self.msgs.setItem(i, c, it)

    def _jump(self, row, _col):
        try:
            t = float(self.msgs.item(row, 0).text())
        except (ValueError, AttributeError):
            return
        span = max(5.0, (self.plot.t1 - self.plot.t0))
        self.plot.t0 = max(self.plot.full[0], t - span / 2)
        self.plot.t1 = min(self.plot.full[1], self.plot.t0 + span)
        self.plot.cur = t
        self.plot.update()
        self._cursor(t)

    def _cursor(self, t):
        tr = self.log.track if self.log else []
        if not tr:
            return
        ts = [p[0] for p in tr]
        i = min(len(tr) - 1, max(0, bisect.bisect_left(ts, t)))
        self.map.set_marker((tr[i][1], tr[i][2]))

    def _from_vehicle(self):
        dlg = LogDownloadDialog(self.page, self)
        dlg.exec()
        if dlg.saved:
            self.open_path(dlg.saved)

    def spectra(self):
        """Спектри позначених полів на видимому відрізку графіка → [(назва, результат)], помилки."""
        from . import fft
        out, errs = [], []
        t0, t1 = (self.plot.t0, self.plot.t1) if self.plot.series else (None, None)
        for name, fld in self._selected[:4]:
            s = self.log.series[name]
            try:
                out.append((f"{name}.{fld}", fft.spectrum(s["t"], s["fields"][fld], t0, t1)))
            except ValueError as e:
                errs.append(f"{name}.{fld}: {e}")
        return out, errs

    def _spectrum(self):
        if not self.log or not self._selected:
            self.page.notify.emit(_T("Спектр"), _T("Відкрийте лог і позначте поля (гіроскоп / акселерометр: IMU, gyroADC…)"),
                                  "warn")
            return
        from . import fft
        res, errs = self.spectra()
        if not res:
            self.page.notify.emit(_T("Спектр"), "\n".join(errs), "err")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(_T("Спектр вібрацій"))
        dlg.resize(820, 520)
        v = QVBoxLayout(dlg)
        plot = SpectrumPlot()
        plot.set_curves([(n, r["freqs"], r["amp"], r["peaks"]) for n, r in res])
        v.addWidget(plot, 1)
        lines = []
        for n, r in res:
            pk = ", ".join(_TF("{0:.0f} Гц ({1:.3g})", f, a) for f, a in r["peaks"]) or _T("немає")
            lines.append(_TF("<b>{0}</b> — дискретизація {1:.0f} Гц, вікно {2}, сегментів {3}; піки: {4}",
                             n, r["fs"], r["nfft"], r["segments"], pk))
        best = max(res, key=lambda x: x[1]["peaks"][0][1] if x[1]["peaks"] else 0)[1]
        lines.append("💡 " + fft.notch_advice(best["peaks"], self.log.kind))
        lines += [f"<span style='color:{kind_color('warn')}'>{e}</span>" for e in errs]
        info = QLabel("<br>".join(lines))
        info.setWordWrap(True)
        info.setTextFormat(Qt.TextFormat.RichText)
        info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(info)
        r = QHBoxLayout()
        r.addStretch(1)
        b = PushButton(_T("Закрити"))
        b.clicked.connect(dlg.reject)
        r.addWidget(b)
        v.addLayout(r)
        self._fft_dlg = dlg
        dlg.show()

    def _export(self):
        if not self.log or not self._selected:
            self.page.notify.emit(_T("Логи"), _T("Відкрийте лог і позначте поля"), "warn")
            return
        names = sorted({n for n, _f in self._selected})
        d = QFileDialog.getExistingDirectory(self, _T("Куди зберегти CSV"), settings.get("drone_log_dir") or "")
        if not d:
            return
        base = os.path.splitext(os.path.basename(self.log.path))[0]
        for n in names:
            with open(os.path.join(d, f"{base}_{n.replace('/', '_')}.csv"), "w", newline="", encoding="utf-8") as f:
                self.log.to_csv(n, f)
        self.page.notify.emit(_T("Логи"), _TF("Збережено {0} CSV у {1}", len(names), d), "ok")


class LogDownloadDialog(QDialog):
    """Список логів на SD-картці апарата (LOG_REQUEST_LIST) → завантаження вибраного у файл."""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.page = page
        self.mav = page.mav
        self.saved = None
        self.setWindowTitle(_T("Логи на апараті"))
        self.resize(560, 380)
        v = QVBoxLayout(self)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        v.addWidget(self.state)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([_T("№"), _T("Дата (UTC)"), _T("Розмір")])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda *_: self._download())
        v.addWidget(self.table, 1)
        self.prog = QProgressBar()
        self.prog.setVisible(False)
        v.addWidget(self.prog)
        r = QHBoxLayout()
        self.b_list = PushButton(FIF.SYNC, _T("Оновити список"))
        self.b_list.clicked.connect(self.refresh)
        self.b_dl = PrimaryPushButton(FIF.DOWNLOAD, _T("Завантажити й відкрити"))
        self.b_dl.clicked.connect(self._download)
        self.b_erase = PushButton(FIF.DELETE, _T("Стерти всі"))
        self.b_erase.clicked.connect(self._erase)
        self.b_close = PushButton(_T("Закрити"))
        self.b_close.clicked.connect(self.reject)
        for b in (self.b_list, self.b_dl, self.b_erase):
            r.addWidget(b)
        r.addStretch(1)
        r.addWidget(self.b_close)
        v.addLayout(r)
        self.entries = []
        self._t0 = 0.0
        self.mav.log_list.connect(self._listed)
        self.mav.log_progress.connect(self._progress)
        self.mav.log_done.connect(self._done)
        self.mav.log_failed.connect(self._failed)
        self.finished.connect(self._cleanup)
        self.refresh()

    def _cleanup(self, *_):
        self.mav.cancel_log()
        for sig, slot in ((self.mav.log_list, self._listed), (self.mav.log_progress, self._progress),
                          (self.mav.log_done, self._done), (self.mav.log_failed, self._failed)):
            try:
                sig.disconnect(slot)
            except TypeError:
                pass

    def _busy(self, on):
        for b in (self.b_list, self.b_dl, self.b_erase):
            b.setEnabled(not on)

    def refresh(self):
        if not self.mav.vehicle():
            self.state.setText(_T("Немає MAVLink-апарата: спершу підключіться (серійний порт, UDP або симулятор)."))
            self._busy(False)
            self.b_dl.setEnabled(False)
            return
        self.state.setText(_T("Запитую список логів…"))
        self._busy(True)
        self.mav.list_logs()

    def _listed(self, entries):
        import datetime
        self.entries = entries
        self._busy(False)
        self.table.setRowCount(len(entries))
        for i, e in enumerate(entries):
            ts = e["time_utc"]
            when = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else "—"
            for c, val in enumerate((str(e["id"]), when, _human(e["size"]))):
                self.table.setItem(i, c, QTableWidgetItem(val))
        if entries:
            self.table.selectRow(len(entries) - 1)
        self.state.setText(_TF("Логів на апараті: {0}", len(entries)) if entries else _T("На апараті немає логів."))

    def _download(self):
        row = self.table.currentRow()
        if not 0 <= row < len(self.entries):
            return
        e = self.entries[row]
        import time as _time
        d = settings.get("drone_log_dir") or os.path.expanduser("~")
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти лог"), os.path.join(d, f"log_{e['id']}.bin"),
                                              _T("Лог DataFlash / ULog (*.bin *.ulg);;Усі (*)"))
        if not path:
            return
        self._path = path
        self._t0 = _time.time()
        self._busy(True)
        self.prog.setVisible(True)
        self.prog.setValue(0)
        self.state.setText(_TF("Завантажую лог {0} ({1})…", e["id"], _human(e["size"])))
        self.mav.download_log(e["id"], e["size"])

    def _progress(self, got, total):
        import time as _time
        self.prog.setValue(int(got * 100 / max(1, total)))
        dt = max(1e-3, _time.time() - self._t0)
        self.state.setText(_TF("{0} з {1} · {2}/с", _human(got), _human(total), _human(got / dt)))

    def _done(self, log_id, data):
        path = self._path
        if data[:4] == b"ULog" and path.lower().endswith(".bin"):
            path = path[:-4] + ".ulg"          # PX4 віддає ULog
        with open(path, "wb") as f:
            f.write(data)
        self.saved = path
        self.page.notify.emit(_T("Логи"), _TF("Лог {0} збережено: {1}", log_id, path), "ok")
        self.accept()

    def _failed(self, err):
        self._busy(False)
        self.prog.setVisible(False)
        self.state.setText(_TF("✗ {0}", err))

    def _erase(self):
        from PyQt6.QtWidgets import QMessageBox
        if QMessageBox.question(self, _T("Стерти логи"), _T("Стерти ВСІ логи на SD-картці апарата? Це незворотно.")) \
                != QMessageBox.StandardButton.Yes:
            return
        self.mav.erase_logs()
        self.table.setRowCount(0)
        self.entries = []
        QTimer.singleShot(800, self.refresh)


def _human(n):
    n = float(n)
    for unit in ("Б", "КБ", "МБ"):
        if n < 1024 or unit == "МБ":
            return _TF("{0:.0f} Б", n) if unit == "Б" else _TF("{0:.1f} КБ", n) if unit == "КБ" else _TF("{0:.1f} МБ", n)
        n /= 1024


# =============================================== SITL ===============================================
class SitlTab(QWidget):
    def __init__(self, page):
        super().__init__()
        from .sitl import AP_VEHICLES, LOCATIONS, PX4_TARGETS, SitlRunner
        self.page = page
        self.runner = SitlRunner()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        top = QHBoxLayout()
        c = Card(_T("SITL — польотник на комп'ютері"),
                 _T("Справжня прошивка ArduPilot або PX4 у симуляції. Після старту програма підключиться як GCS на UDP 14550."))
        f = self.form = QFormLayout()
        self.ap = ComboBox()
        for k, t in (("ardupilot", "ArduPilot (sim_vehicle.py)"), ("px4", "PX4 (make px4_sitl)"), ("custom", _T("Своя команда"))):
            self.ap.addItem(t, userData=k)
        self.ap.setCurrentIndex(max(0, self.ap.findData(settings.get("sitl_ap") or "ardupilot")))
        self.ap.currentIndexChanged.connect(self._sync)
        f.addRow(_T("Автопілот"), self.ap)
        dr = QHBoxLayout()
        self.root = LineEdit()
        self.root.setPlaceholderText(_T("каталог з кодом: ~/ardupilot або ~/PX4-Autopilot"))
        self.root.setText(settings.get("sitl_root") or "")
        dr.addWidget(self.root, 1)
        b = ToolButton(FIF.FOLDER)
        b.setToolTip(_T("Обрати каталог…"))
        b.clicked.connect(self._pick)
        dr.addWidget(b)
        f.addRow(_T("Код"), dr)
        self.vehicle = ComboBox()
        for v in AP_VEHICLES:
            self.vehicle.addItem(v)
        self.vehicle.currentIndexChanged.connect(self._frames)
        f.addRow(_T("Апарат"), self.vehicle)
        self.frame = ComboBox()
        f.addRow(_T("Рама / модель"), self.frame)
        self.loc = ComboBox()
        for k in LOCATIONS:
            self.loc.addItem(k)
        f.addRow(_T("Місце старту"), self.loc)
        self.speed = QSpinBox()
        self.speed.setRange(1, 20)
        self.speed.setSuffix("×")
        f.addRow(_T("Прискорення"), self.speed)
        self.dds = QCheckBox(_T("увімкнути DDS (ArduPilot → ROS 2, агент на UDP 2019)"))
        f.addRow("", self.dds)
        self.extra = LineEdit()
        self.extra.setPlaceholderText(_T("додаткові аргументи"))
        f.addRow(_T("Ще"), self.extra)
        self.custom = LineEdit()
        self.custom.setPlaceholderText("docker run --rm -it --net=host … / ./arducopter --model quad …")
        self.custom.setText(settings.get("sitl_custom") or "")
        f.addRow(_T("Команда"), self.custom)
        c.body.addLayout(f)
        self.preview = QLabel("")
        self.preview.setFont(mono_font())
        self.preview.setWordWrap(True)
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        c.body.addWidget(self.preview)
        r = QHBoxLayout()
        self.b_run = PrimaryPushButton(FIF.PLAY, _T("Запустити SITL"))
        self.b_run.clicked.connect(self._toggle)
        r.addWidget(self.b_run)
        self.chip = Chip(_T("зупинено"), "dim")
        r.addWidget(self.chip)
        b = PushButton(FIF.COPY, _T("Команда"))
        b.clicked.connect(lambda: copy_text(self.preview.text()))
        r.addWidget(b)
        b = PushButton(FIF.CONNECT, _T("Підключитися (UDP 14550)"))
        b.clicked.connect(lambda: self.page.connect_udp(14550))
        r.addWidget(b)
        r.addStretch(1)
        c.body.addLayout(r)
        top.addWidget(c, 3)
        ros = Card(_T("Польотник ↔ ROS 2"),
                   _T("PX4 (uXRCE-DDS) і ArduPilot (AP_DDS) публікують теми ROS 2 через агента XRCE-DDS. Агент запускається "
                      "в розділі ROS 2 → micro-ROS з готовим профілем."))
        for k, t in (("px4", _T("Відкрити агента: профіль PX4")), ("ardupilot", _T("Відкрити агента: профіль ArduPilot"))):
            b = PushButton(t)
            b.clicked.connect(lambda _=False, kk=k: self.page.open_ros2.emit(kk))
            ros.body.addWidget(b)
        for aid, t in (("53-px4-ros2", _T("📖 PX4 + ROS 2: offboard, теми, QoS")), ("56-sitl", _T("📖 SITL: встановлення й запуск")),
                       ("44-mavlink", _T("📖 MAVLink: як влаштований"))):
            b = PushButton(t)
            b.clicked.connect(lambda _=False, a=aid: self.page.open_article.emit(a))
            ros.body.addWidget(b)
        ros.body.addStretch(1)
        top.addWidget(ros, 2)
        lay.addLayout(top)
        self.out = LogView(8000)
        lay.addWidget(self.out, 1)
        self.runner.line.connect(lambda ln: self.out.log(ln, "rx", stamp=False))
        self.runner.started.connect(lambda: self.chip.set(_T("працює, чекаю на готовність…"), "warn"))
        self.runner.ready.connect(self._ready)
        self.runner.finished.connect(self._finished)
        for w in (self.root, self.extra, self.custom):
            w.textChanged.connect(self._update_preview)
        for w in (self.vehicle, self.frame, self.loc):
            w.currentIndexChanged.connect(self._update_preview)
        self.speed.valueChanged.connect(self._update_preview)
        self.dds.toggled.connect(self._update_preview)
        self._px4_targets = PX4_TARGETS
        self._ap_vehicles = AP_VEHICLES
        self._sync()

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, _T("Каталог ArduPilot / PX4"), self.root.text() or os.path.expanduser("~"))
        if d:
            self.root.setText(d)

    def _sync(self, *_):
        k = self.ap.currentData()
        for w, on in ((self.vehicle, k == "ardupilot"), (self.dds, k == "ardupilot"), (self.custom, k == "custom"),
                      (self.frame, k != "custom"), (self.speed, k != "custom"), (self.loc, k != "custom"),
                      (self.extra, k != "custom")):
            self.form.setRowVisible(w, on)
        self.root.setEnabled(k != "custom")
        self._frames()

    def _frames(self, *_):
        k = self.ap.currentData()
        self.frame.blockSignals(True)
        self.frame.clear()
        if k == "px4":
            self.frame.addItems(self._px4_targets)
        elif k == "ardupilot":
            self.frame.addItems(self._ap_vehicles.get(self.vehicle.currentText(), ["quad"]))
        self.frame.blockSignals(False)
        self._update_preview()

    def command(self):
        from .sitl import ardupilot_cmd, custom_cmd, px4_cmd
        k = self.ap.currentData()
        root = os.path.expanduser(self.root.text().strip())
        if k == "ardupilot":
            args, cwd = ardupilot_cmd(root, self.vehicle.currentText(), self.frame.currentText() or "quad",
                                      self.loc.currentText(), self.speed.value(), self.extra.text(), self.dds.isChecked())
            return args, cwd, {}
        if k == "px4":
            return px4_cmd(root, self.frame.currentText() or "gz_x500", self.loc.currentText(), self.speed.value(),
                           self.extra.text())
        args, cwd = custom_cmd(self.custom.text())
        return args, cwd, {}

    def _update_preview(self, *_):
        import shlex
        try:
            args, cwd, env = self.command()
        except ValueError as e:
            self.preview.setText(str(e))
            return
        env_txt = " ".join(f"{k}={v}" for k, v in env.items())
        self.preview.setText(((f"cd {shlex.quote(cwd)} && " if cwd else "") + (env_txt + " " if env_txt else "") +
                              " ".join(shlex.quote(a) for a in args)))

    def _toggle(self):
        from .sitl import missing_tool
        if self.runner.running():
            self.runner.stop()
            return
        args, cwd, env = self.command()
        problem = missing_tool(args, cwd)
        if problem:
            self.out.log("✗ " + problem, "err")
            self.out.log(_T("Підказка: інструкція зі встановлення — у довіднику, стаття «SITL»."), "dim")
            return
        settings.put(sitl_ap=self.ap.currentData(), sitl_root=self.root.text().strip(), sitl_custom=self.custom.text())
        self.out.log("$ " + self.preview.text(), "dim")
        self.runner.start(args, cwd, env)
        self.b_run.setText(_T("Зупинити SITL"))
        self.b_run.setIcon(FIF.CLOSE)

    def _ready(self):
        self.chip.set(_T("готовий ✓"), "ok")
        if not self.page.link.is_open():
            self.page.connect_udp(14550)

    def _finished(self, code):
        self.chip.set(_TF("завершено (код {0})", code), "dim" if code == 0 else "err")
        self.b_run.setText(_T("Запустити SITL"))
        self.b_run.setIcon(FIF.PLAY)


# =============================================== Калькулятори ===============================================
def _dspin(lo, hi, val, dec=1, suffix="", step=None):
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setValue(val)
    if suffix:
        s.setSuffix(" " + suffix)
    if step:
        s.setSingleStep(step)
    return s


def _ispin(lo, hi, val, suffix=""):
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(val)
    if suffix:
        s.setSuffix(" " + suffix)
    return s


class _CalcCard(Card):
    """Картка калькулятора: поля зліва, результат справа (оновлюється при кожній зміні)."""

    def __init__(self, title, subtitle, fields, fn):
        super().__init__(title, subtitle)
        row = QHBoxLayout()
        form = QFormLayout()
        self.w = {}
        for key, label, widget in fields:
            self.w[key] = widget
            form.addRow(label, widget)
            sig = getattr(widget, "valueChanged", None) or getattr(widget, "currentIndexChanged", None)
            sig.connect(self.update_result)
        row.addLayout(form, 1)
        self.out = QLabel("")
        self.out.setTextFormat(Qt.TextFormat.RichText)
        self.out.setWordWrap(True)
        self.out.setMinimumWidth(240)
        self.out.setAlignment(Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.out, 1)
        self.body.addLayout(row)
        self.fn = fn
        self._restyle_out()
        settings.changed.connect(self._restyle_out)

    def _restyle_out(self):
        """Блок результату — кольори з теми; HTML результату теж перебудовується (кольори рівнів)."""
        if not theme_changed(self.out):
            return
        self.out.setStyleSheet(f"QLabel {{ color: {color('text')}; background: {color('accent_soft')};"
                               f" border: 1px solid {color('border')}; border-radius: {RADIUS['md'] + 2}px;"
                               f" padding: 10px 12px; }}")
        self.update_result()

    def v(self, k):
        w = self.w[k]
        return w.currentData() if hasattr(w, "currentData") else w.value()

    def update_result(self, *_):
        try:
            self.out.setText(self.fn(self))
        except (ValueError, ZeroDivisionError) as e:
            self.out.setText(f"<span style='color:{kind_color('err')}'>{e}</span>")


def _chem():
    c = ComboBox()
    for k in calc.CELL:
        c.addItem(k, userData=k)
    return c


def _row(label, value, kind=None):
    col = kind_color(kind) if kind in ("ok", "warn", "err") else ""
    st = f" style='color:{col}'" if col else ""
    return (f"<tr><td style='padding-right:12px;color:{color('text_secondary')}'>{label}</td>"
            f"<td><b{st}>{value}</b></td></tr>")


def _table(rows):
    return "<table>" + "".join(rows) + "</table>"


class CalcTab(QScrollArea):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        g = QGridLayout(inner)
        g.setContentsMargins(0, 8, 8, 8)
        g.setSpacing(12)
        self.cards = [self._pack(), self._time(), self._twr(), self._prop(), self._c(), self._range(), self._link()]
        self.grid = g
        self._cols = 0
        self._layout_cards(2)
        self.setWidget(inner)

    def _layout_cards(self, cols):
        """Картки в cols стовпців; на вузькому вікні — один стовпець замість горизонтальної прокрутки."""
        if cols == self._cols:
            return
        self._cols = cols
        for c in self.cards:
            self.grid.removeWidget(c)
        for i, c in enumerate(self.cards):
            self.grid.addWidget(c, i // cols, i % cols)
        for r in range(len(self.cards) + 1):
            self.grid.setRowStretch(r, 0)
        self.grid.setRowStretch((len(self.cards) + cols - 1) // cols, 1)

    def resizeEvent(self, e):
        # два стовпці, лише коли обидві картки вміщаються без обрізання
        two = max(c.minimumSizeHint().width() for c in self.cards) * 2 + 32
        self._layout_cards(2 if self.viewport().width() >= two else 1)
        super().resizeEvent(e)

    def _pack(self):
        def fn(c):
            p = calc.pack(c.v("s"), c.v("p"), c.v("cap"), c.v("chem"), c.v("c"))
            return _table([_row(_T("Номінальна напруга"), f"{p['v_nominal']:.1f} V"),
                           _row(_T("Повна / порожня"), f"{p['v_full']:.2f} / {p['v_empty']:.1f} V"),
                           _row(_T("Ємність"), f"{p['capacity_mah']:.0f} mAh"), _row(_T("Енергія"), f"{p['energy_wh']:.1f} Wh",
                                                                                     "warn" if p["energy_wh"] > 100 else None),
                           _row(_T("Макс. струм (C)"), f"{p.get('max_current_a', 0):.0f} A")]) + \
                (f"<p style='color:{kind_color('warn')}'>" + _T("> 100 Wh: обмеження авіаперевезень (IATA)") + "</p>"
                 if p["energy_wh"] > 100 else "")
        return _CalcCard(_T("Збірка батареї"), _T("Конфігурація SxP: напруга, ємність, енергія"),
                         [("chem", _T("Хімія"), _chem()), ("s", _T("Банок послідовно (S)"), _ispin(1, 14, 4)),
                          ("p", _T("Паралельно (P)"), _ispin(1, 10, 1)), ("cap", _T("Ємність банки"), _ispin(100, 50000, 1500, "mAh")),
                          ("c", _T("C-рейтинг"), _ispin(0, 200, 100))], fn)

    def _time(self):
        def fn(c):
            t = calc.flight_time(c.v("cap"), c.v("cur"), c.v("use") / 100)
            return _table([_row(_T("Час польоту"), f"{int(t)}:{int(t * 60 % 60):02d}" if t else "—"),
                           _row(_T("Використано"), f"{c.v('cap') * c.v('use') / 100:.0f} mAh")]) + \
                f"<p style='color:{color('text_secondary')}'>" + _T("Середній струм: зависання ~ ⅓–½ від струму на повному газі; "
                                              "фрістайл — більше. Залишайте 20 % ємності (LiPo не любить глибокого розряду).") + "</p>"
        return _CalcCard(_T("Час польоту"), _T("За ємністю й середнім струмом"),
                         [("cap", _T("Ємність"), _ispin(100, 100000, 1500, "mAh")),
                          ("cur", _T("Середній струм"), _dspin(0.1, 500, 18, 1, "A")),
                          ("use", _T("Використовувана частка"), _ispin(50, 100, 80, "%"))], fn)

    def _twr(self):
        names = {"too_low": (_T("замало для стабільного польоту"), "err"), "cruiser": (_T("кінематограф / довгі польоти"), "ok"),
                 "freestyle": (_T("фрістайл"), "ok"), "racing": (_T("гонки"), "warn")}

        def fn(c):
            h = calc.hover(c.v("auw"), c.v("m"), c.v("thr"), c.v("s"), "LiPo", c.v("eff") or None)
            v = names[h["verdict"]]
            rows = [_row(_T("Тяговоозброєність"), f"{h['twr']:.2f} : 1", v[1]), _row(_T("Клас"), v[0]),
                    _row(_T("Сумарна тяга"), f"{h['total_thrust_g']:.0f} g"),
                    _row(_T("Газ висіння ≈"), f"{h['hover_throttle_pct']:.0f} %" if h["hover_throttle_pct"] else "—")]
            if "hover_current_a" in h:
                rows += [_row(_T("Потужність висіння"), f"{h['hover_power_w']:.0f} W"),
                         _row(_T("Струм висіння"), f"{h['hover_current_a']:.1f} A")]
            return _table(rows)
        return _CalcCard(_T("Тяга й висіння"), _T("Тяга мотора — з таблиць виробника для вашого пропелера й напруги"),
                         [("auw", _T("Злітна маса (AUW)"), _ispin(50, 50000, 650, "g")), ("m", _T("Моторів"), _ispin(1, 16, 4)),
                          ("thr", _T("Макс. тяга мотора"), _ispin(50, 50000, 1100, "g")), ("s", _T("Банок (S)"), _ispin(1, 14, 6)),
                          ("eff", _T("ККД у висінні (0 — не рахувати)"), _dspin(0, 30, 6, 1, "g/W"))], fn)

    def _prop(self):
        def fn(c):
            p = calc.prop(c.v("kv"), c.v("s"), c.v("d"), c.v("pitch") or None)
            mk = "ok" if p["mach"] < 0.6 else "warn" if p["mach"] < 0.8 else "err"
            rows = [_row(_T("Оберти без навантаження"), f"{p['rpm_no_load']:.0f} rpm"),
                    _row(_T("Під навантаженням ≈"), f"{p['rpm_loaded']:.0f} rpm"),
                    _row(_T("Швидкість кінця лопаті"), f"{p['tip_speed_ms']:.0f} m/s"),
                    _row(_T("Число Маха"), f"{p['mach']:.2f}", mk)]
            if "pitch_speed_kmh" in p:
                rows.append(_row(_T("Швидкість кроку"), f"{p['pitch_speed_kmh']:.0f} km/h"))
            return _table(rows) + (f"<p style='color:{kind_color('warn')}'>" + _T("> 0.8 Маха: різко падає ККД і росте шум — менший KV "
                                                                    "або пропелер") + "</p>" if p["mach"] >= 0.8 else "")
        return _CalcCard(_T("Мотор і пропелер"), _T("KV × напруга → оберти; швидкість кінця лопаті"),
                         [("kv", "KV", _ispin(100, 10000, 1950, "rpm/V")), ("s", _T("Банок (S)"), _ispin(1, 14, 6)),
                          ("d", _T("Діаметр"), _dspin(1, 40, 5.1, 1, "in", 0.1)),
                          ("pitch", _T("Крок (0 — не рахувати)"), _dspin(0, 20, 4.3, 1, "in", 0.1))], fn)

    def _c(self):
        def fn(c):
            allowed, margin = calc.c_check(c.v("cap"), c.v("c"), c.v("i"))
            need = calc.required_c(c.v("cap"), c.v("i"))
            k = "ok" if margin is not None and margin >= 20 else "warn" if margin is not None and margin >= 0 else "err"
            return _table([_row(_T("Дозволений струм"), f"{allowed:.0f} A"), _row(_T("Запас"), f"{margin:+.0f} %", k),
                           _row(_T("Потрібний C-рейтинг"), f"{need:.0f} C"),
                           _row(_T("Реалістично (½ від заявленого)"), f"{allowed / 2:.0f} A",
                                "ok" if allowed / 2 >= c.v("i") else "warn")])
        return _CalcCard(_T("C-рейтинг"), _T("Чи витримає батарея піковий струм"),
                         [("cap", _T("Ємність"), _ispin(100, 100000, 1500, "mAh")), ("c", _T("C-рейтинг"), _ispin(1, 300, 100)),
                          ("i", _T("Піковий струм"), _dspin(1, 1000, 120, 0, "A"))], fn)

    def _range(self):
        def fn(c):
            r = calc.range_km(c.v("t"), c.v("v"), c.v("res") / 100)
            return _table([_row(_T("Радіус (туди й назад)"), f"{r:.1f} km"),
                           _row(_T("Шлях в один бік без повернення"), f"{c.v('t') / 60 * c.v('v') * (1 - c.v('res') / 100):.1f} km")])
        return _CalcCard(_T("Дальність"), _T("Радіус дії з поверненням і резервом"),
                         [("t", _T("Час польоту"), _dspin(1, 600, 20, 0, "min")), ("v", _T("Крейсерська швидкість"),
                                                                                    _dspin(5, 300, 50, 0, "km/h")),
                          ("res", _T("Резерв"), _ispin(0, 60, 20, "%"))], fn)

    def _link(self):
        def fn(c):
            km = calc.link_budget(calc.mw_to_dbm(c.v("mw")), c.v("sens"), c.v("f"), c.v("g"), c.v("m"))
            return _table([_row(_T("Потужність"), f"{calc.mw_to_dbm(c.v('mw')):.1f} dBm"),
                           _row(_T("Теоретична дальність"), f"{km:.1f} km")]) + \
                f"<p style='color:{color('text_secondary')}'>" + _T("Вільний простір, пряма видимість. Реально — у 2–5 разів менше через зону Френеля, "
                                              "перешкоди й орієнтацію антен.") + "</p>"
        sens = _dspin(-150, -50, -105, 0, "dBm")
        sens.setToolTip(_T("ELRS 2.4 ГГц: 500 Гц ≈ −105, 250 Гц ≈ −108, 50 Гц ≈ −115 dBm; 900 МГц 25 Гц ≈ −123 dBm"))
        return _CalcCard(_T("Бюджет радіолінії"), _T("Оцінка дальності за потужністю й чутливістю приймача"),
                         [("mw", _T("Потужність TX"), _ispin(1, 10000, 250, "mW")), ("sens", _T("Чутливість RX"), sens),
                          ("f", _T("Частота"), _ispin(100, 6000, 2440, "MHz")), ("g", _T("Підсилення антен (сума)"),
                                                                                _dspin(-10, 30, 4, 1, "dBi")),
                          ("m", _T("Запас на завмирання"), _dspin(0, 40, 10, 0, "dB"))], fn)
