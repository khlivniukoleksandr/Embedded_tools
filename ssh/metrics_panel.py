"""Вкладка «Метрики»: огляд усіх пристроїв (таблиця з оцінкою стану) і детальний перегляд пристрою
(плитки-показники, висновки, графіки температури / RAM / навантаження / пінгу / диска, живлення, події).
Звіти по кількох пристроях — у PDF / Excel (див. metrics_export.py)."""
from core.i18n import _T, _TF
import json
import time

from PyQt6.QtCore import QDateTime, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QScrollArea, QFrame, QFileDialog, QMessageBox, QListWidget,
    QListWidgetItem, QTabWidget, QTableWidget, QTableWidgetItem, QAbstractItemView, QHeaderView, QDateTimeEdit, QLabel
)
from qfluentwidgets import (ComboBox, PushButton, PrimaryPushButton, BodyLabel, StrongBodyLabel, CardWidget,
                            CaptionLabel, TransparentPushButton, TransparentToolButton)
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.theme import FONT_PX, RADIUS, SPACE, tok
from core.ui import kind_color, set_font_px, set_secondary, theme_changed
from .menu_icons import plain
from core.bg import LatestJob
from core.charts import LineChart, FlagTimeline, downsample, flag_runs
from . import metrics_report as mr
from . import power_status

RANGES = [(_T("1 година"), 3600), (_T("6 годин"), 6 * 3600), (_T("24 години"), 24 * 3600), (_T("3 доби"), 3 * 86400),
          (_T("7 днів"), 7 * 86400), (_T("30 днів"), 30 * 86400), (_T("Уся історія"), -1), (_T("Свій період…"), 0)]
RETENTION = [7, 14, 30, 90, 180]
# рівень показника → стан палітри логів/бейджів (колір залежить від теми)
LEVEL_KIND = {"ok": "ok", "warn": "warn", "bad": "err"}
EVENT_KIND = {"offline": "err", "online": "ok", "alert": "warn"}
# для огляду не потрібні clock/volts — менше колонок, швидше читання
STAT_COLS = ("ping", "temp", "load", "mem", "disk", "throttled", "failed")
CHARTS = (("temp", "max"), ("mem", "mean"), ("load", "max"), ("ping", "max"), ("disk", "mean"))
FLAG_LANES = [(_T("Недостатня напруга"), "#ef4444", 0), (_T("Тротлінг"), "#fb923c", 2),
              (_T("Обмеження частоти"), "#facc15", 1), (_T("М'яке обмеж. темп."), "#a855f7", 3)]


def quantum(span):
    """Крок, з яким «ковзний» період вважається тим самим (кеш статистики): 1 год → 15 с, 24 год → ~43 с,
    30 днів → ~22 хв. За такий зсув статистика великого періоду помітно не змінюється."""
    return max(15.0, span / 2000.0)


def fmt_size(n):
    for i, unit in enumerate((_T("Б"), _T("КБ"), _T("МБ"), _T("ГБ"))):
        if n < 1024 or i == 3:
            return f"{n:.0f} {unit}" if i == 0 else f"{n:.1f} {unit}"
        n /= 1024.0


class _NumItem(QTableWidgetItem):
    """Комірка, що сортується за числом, а не за текстом."""

    def __init__(self, text, value):
        super().__init__(text)
        self.value = value if value is not None else float("-inf")

    def __lt__(self, other):
        if isinstance(other, _NumItem):
            return self.value < other.value
        return super().__lt__(other)


def level_color(lvl):
    """Колір рівня ok / warn / bad у поточній темі (None — без підсвічування)."""
    kind = LEVEL_KIND.get(lvl)
    return kind_color(kind) if kind else None


def dot(kind):
    """Кольорова крапка стану для rich-text міток (замість емодзі-кружечків)."""
    return f"<span style='color:{kind_color(kind)}'>●</span>"


class KpiTile(QFrame):
    def __init__(self, title):
        super().__init__()
        self.setObjectName("kpi")
        self._lvl = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACE["md"], SPACE["sm"], SPACE["md"], SPACE["sm"])
        lay.setSpacing(0)
        lay.addWidget(set_secondary(CaptionLabel(title)))
        self.value = QLabel("—")
        f = self.value.font()
        f.setPointSizeF(f.pointSizeF() * 1.6)
        f.setBold(True)
        self.value.setFont(f)
        lay.addWidget(self.value)
        self.sub = set_secondary(CaptionLabel(""))
        self.sub.setWordWrap(True)
        lay.addWidget(self.sub)
        self._restyle()
        settings.changed.connect(self._restyle)

    def _restyle(self):
        if not theme_changed(self):
            return
        t = tok()
        self.setStyleSheet(f"QFrame#kpi {{ background: {t['surface']}; border: 1px solid {t['border']};"
                           f" border-radius: {RADIUS['lg']}px; }}")
        self._paint_value()

    def _paint_value(self):
        col = level_color(self._lvl)
        self.value.setStyleSheet(f"color: {col};" if col else "")

    def set(self, value, sub="", lvl=None):
        self.value.setText(value)
        self._lvl = lvl
        self._paint_value()
        self.sub.setText(sub)


class MetricsPanel(QWidget):
    collect_now = pyqtSignal()           # зібрати метрики зараз (опитування груп)
    enable_monitoring = pyqtSignal()     # увімкнути фоновий моніторинг

    def __init__(self, store, sessions_file, parent=None):
        super().__init__(parent)
        self.store = store
        self.sessions_file = sessions_file
        self._stats_cache = {}               # (пристрій, t0//q, t1//q) → статистика
        self._dev_cache = {}                 # те саме для детального перегляду
        self._ov_job = LatestJob(self, "metrics-ov")
        self._dev_job = LatestJob(self, "metrics-dev")

        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["lg"], SPACE["lg"], SPACE["lg"], SPACE["md"])
        root.setSpacing(SPACE["md"])

        # ---------------- верхня панель ----------------
        top = QHBoxLayout()
        top.setSpacing(SPACE["sm"])
        top.addWidget(set_secondary(BodyLabel(_T("Період:"))))
        self.range_combo = ComboBox()
        self.range_combo.addItems([r[0] for r in RANGES])
        self.range_combo.setCurrentIndex(2)
        self.range_combo.currentIndexChanged.connect(self._on_range)
        top.addWidget(self.range_combo)
        now = time.time()
        self.from_edit = self._dt(now - 86400)
        self.to_edit = self._dt(now)
        self.lbl_from, self.lbl_to = BodyLabel(_T("з")), BodyLabel(_T("по"))
        for w in (self.lbl_from, self.from_edit, self.lbl_to, self.to_edit):
            top.addWidget(w)
            w.setVisible(False)
        self.from_edit.dateTimeChanged.connect(lambda *_: self._debounce.start())
        self.to_edit.dateTimeChanged.connect(lambda *_: self._debounce.start())
        btn = TransparentToolButton(FIF.SYNC)
        btn.setToolTip(_T("Оновити"))
        btn.clicked.connect(self.refresh_all)
        top.addWidget(btn)
        self.busy_lbl = set_secondary(CaptionLabel(""))
        top.addWidget(self.busy_lbl)
        for j in (self._ov_job, self._dev_job):
            j.busy_changed.connect(self._on_busy)
        top.addStretch()
        self.btn_report = PrimaryPushButton(FIF.DOCUMENT, plain(_T("📄 Звіт…")))
        self.btn_report.setToolTip(_T("PDF / Excel: зведений документ по кількох пристроях: статистика, оцінка, графіки, події"))
        self.btn_report.clicked.connect(self.open_report)
        top.addWidget(set_secondary(BodyLabel(_T("Зберігати:"))))
        self.retention = ComboBox()
        self.retention.addItems([_TF('{0} днів', d) for d in RETENTION])
        cur = int(settings.get("metrics_retention_days") or 30)
        self.retention.setCurrentIndex(RETENTION.index(cur) if cur in RETENTION else 2)
        self.retention.setToolTip(_T("Скільки днів зберігати історію вимірювань (довше — більше даних для звітів)"))
        self.retention.currentIndexChanged.connect(self._on_retention)
        top.addWidget(self.retention)
        self.btn_clear_all = TransparentToolButton(FIF.DELETE)
        self.btn_clear_all.setToolTip(_T("Видалити всю історію вимірювань і подій усіх пристроїв і стиснути файл бази"))
        self.btn_clear_all.clicked.connect(self.clear_all)
        top.addWidget(self.btn_clear_all)
        top.addSpacing(SPACE["sm"])
        top.addWidget(self.btn_report)
        root.addLayout(top)

        # Банер: без фонового моніторингу метрики не збираються — раніше вкладка просто лишалась порожньою
        self.banner = QFrame()
        self.banner.setObjectName("mbanner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(SPACE["md"], SPACE["sm"], SPACE["md"], SPACE["sm"])
        bl.setSpacing(SPACE["sm"])
        self.banner_text = BodyLabel("")
        self.banner_text.setWordWrap(True)
        bl.addWidget(self.banner_text, 1)
        b_now = TransparentPushButton(FIF.SYNC, plain(_T("🔄 Зібрати зараз")))
        b_now.clicked.connect(self.collect_now.emit)
        bl.addWidget(b_now)
        b_on = PrimaryPushButton(FIF.PLAY, plain(_T("▶ Увімкнути збір у фоні")))
        b_on.clicked.connect(self.enable_monitoring.emit)
        bl.addWidget(b_on)
        root.addWidget(self.banner)
        settings.changed.connect(self._update_banner)
        self._update_banner()
        settings.changed.connect(self._on_theme)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_overview(), plain(_T("📊 Огляд усіх пристроїв")))
        self.tabs.addTab(self._build_device(), plain(_T("📈 Пристрій")))
        self.tabs.currentChanged.connect(lambda _: self.refresh_all())
        root.addWidget(self.tabs, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(15_000)
        self._timer.timeout.connect(lambda: self.isVisible() and self.refresh_all())
        self._timer.start()
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(700)
        self._debounce.timeout.connect(self.refresh_all)

        self.reload_devices()
        theme_changed(self)
        self._paint_chrome()

    def _paint_chrome(self):
        """Кольори банера та іконки вкладок у поточній темі."""
        t = tok()
        self.banner.setStyleSheet(f"QFrame#mbanner {{ background: {t['warning_soft']};"
                                  f" border: 1px solid {t['warning_border']}; border-radius: {RADIUS['lg']}px; }}")
        self.tabs.setTabIcon(0, FIF.TILES.icon())
        self.tabs.setTabIcon(1, FIF.PIE_SINGLE.icon())

    def _on_theme(self):
        if not theme_changed(self):
            return
        self._paint_chrome()
        self._invalidate()
        self.refresh_all()          # кольори рівнів у таблиці/подіях беруться з теми під час заповнення

    def _update_banner(self):
        on = bool(settings.get("monitor_enabled"))
        self.banner.setVisible(not on)
        last = self.store.last_sample_ts()
        when = (_TF("Останній вимір: {0}.", time.strftime("%Y-%m-%d %H:%M", time.localtime(last))) if last
                else _T("Вимірів ще немає."))
        self.banner_text.setText(plain(_T("⏸ Фоновий збір метрик вимкнено: нові дані з'являються лише під час відкриття "
                                    "цієї вкладки або після «Оновити зараз» у «Стані груп».")) + " " + when)

    @staticmethod
    def _dt(ts):
        e = QDateTimeEdit(QDateTime.fromSecsSinceEpoch(int(ts)))
        e.setCalendarPopup(True)
        e.setDisplayFormat("dd.MM.yyyy HH:mm")
        return e

    # ================================ огляд ================================
    def _build_overview(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        self.ov_summary = BodyLabel("")
        self.ov_summary.setWordWrap(True)
        lay.addWidget(self.ov_summary)
        self.ov = QTableWidget(0, 13)
        self.ov.setHorizontalHeaderLabels([_T("Пристрій"), _T("Група"), _T("Оцінка"), _T("Доступність"), _T("Простій"), _T("Темп. макс"),
                                           _T("RAM сер."), _T("Load макс"), _T("Пінг p95"), _T("Диск"), _T("Недост. напруга"),
                                           _T("Вимірювань"), _T("Останнє вимірювання")])
        self.ov.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ov.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ov.setSortingEnabled(True)
        self.ov.verticalHeader().setVisible(False)
        self.ov.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.ov.horizontalHeader().setStretchLastSection(True)
        self.ov.cellDoubleClicked.connect(self._ov_open)
        self.ov.setToolTip(_T("Подвійний клік — детальні графіки пристрою. Клік по заголовку — сортування."))
        lay.addWidget(self.ov, 1)
        r = QHBoxLayout()
        b = PushButton(FIF.DOCUMENT, plain(_T("📄 Звіт по виділених…")))
        b.clicked.connect(lambda: self.open_report(self._ov_selected()))
        r.addWidget(b)
        hint = CaptionLabel(_T("Оцінка: зелений — норма, жовтий — увага, червоний — проблема. Наведіть на оцінку, щоб "
                            "побачити причини."))
        set_secondary(hint)
        hint.setWordWrap(True)
        r.addWidget(hint, 1)
        lay.addLayout(r)
        return w

    def _ov_selected(self):
        rows = sorted({i.row() for i in self.ov.selectedIndexes()})
        return [self.ov.item(r, 0).text() for r in rows]

    def _ov_open(self, row, _col):
        self.select_device(self.ov.item(row, 0).text())

    def refresh_overview(self):
        t0, t1 = self._period()
        names = self._all_names()
        q = quantum(t1 - t0)
        kb = (int(t0 // q), int(t1 // q))
        store, cache = self.store, self._stats_cache
        if len(cache) > 2000:
            cache.clear()

        def work(ctx):
            out = {}
            for i, n in enumerate(names):
                ctx.check()
                st = cache.get((n,) + kb)
                if st is None:
                    st = mr.compute_stats(store.query_cols(n, t0, t1, cols=STAT_COLS), t0, t1)
                    cache[(n,) + kb] = st
                out[n] = st
                if len(names) > 3:
                    ctx.progress((i + 1, len(names)))
            return out

        self._ov_job.run(work, lambda res: self._fill_overview(names, res, t0, t1),
                         on_progress=lambda p: self.busy_lbl.setText(_TF("⏳ Обчислення… {0}/{1}", *p)),
                         on_error=self._on_error)

    def _fill_overview(self, names, stats, t0, t1):
        meta = mr.read_profiles_meta(self.sessions_file)
        self.ov.setUpdatesEnabled(False)
        self.ov.setSortingEnabled(False)
        self.ov.setRowCount(len(names))
        counts = {"ok": 0, "warn": 0, "bad": 0, "nodata": 0}
        for r, n in enumerate(names):
            st = stats[n]
            counts[st["verdict"]] += 1
            g = lambda k, f: (st.get(k) or {}).get(f)
            last = max(filter(None, (st["last"], self.store.last_ts(n))), default=None)   # живе, не з кешу
            cells = [
                (QTableWidgetItem(n), None),
                (QTableWidgetItem(meta.get(n, {}).get("group", "")), None),
                (_NumItem(mr.VERDICT_TEXT[st["verdict"]], {"bad": 3, "warn": 2, "ok": 1, "nodata": 0}[st["verdict"]]),
                 {"ok": "ok", "warn": "warn", "bad": "bad"}.get(st["verdict"])),
                (_NumItem(mr.fmt_v(st["availability"], 2, "%"), st["availability"]), mr.level("availability", st["availability"])),
                (_NumItem(mr.fmt_duration(st["downtime"]) if st["downtime"] else "—", st["downtime"]),
                 "warn" if st["downtime"] else None),
                (_NumItem(mr.fmt_v(g("temp", "max"), 1, "°C"), g("temp", "max")), mr.level("temp", g("temp", "max"))),
                (_NumItem(mr.fmt_v(g("mem", "avg"), 0, "%"), g("mem", "avg")), mr.level("mem", g("mem", "avg"))),
                (_NumItem(mr.fmt_v(g("load", "max"), 2), g("load", "max")), None),
                (_NumItem(mr.fmt_v(g("ping", "p95"), 0, _T("мс")), g("ping", "p95")), mr.level("ping", g("ping", "p95"))),
                (_NumItem(mr.fmt_v(g("disk", "last"), 0, "%"), g("disk", "last")), mr.level("disk", g("disk", "last"))),
                (_NumItem("—" if st["undervolt_pct"] is None else f"{st['undervolt_pct']:.1f}%", st["undervolt_pct"]),
                 mr.level("undervolt_pct", st["undervolt_pct"])),
                (_NumItem(str(st["samples"]), st["samples"]), None),
                (_NumItem(mr.fmt_dt(last), last), None),
            ]
            for c, (it, lvl) in enumerate(cells):
                if lvl in LEVEL_KIND:
                    it.setForeground(QColor(level_color(lvl)))
                if c == 2:
                    it.setToolTip("\n".join(st["reasons"]))
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                self.ov.setItem(r, c, it)
        self.ov.setSortingEnabled(True)
        self.ov.setUpdatesEnabled(True)
        parts = [_TF('Пристроїв: {0}', len(names))]
        for k, label in (("ok", _T("🟢 норма")), ("warn", _T("🟡 увага")), ("bad", _T("🔴 проблема")), ("nodata", _T("⚪ без даних"))):
            if counts[k]:
                parts.append(f"{dot(LEVEL_KIND.get(k, 'dim'))} {plain(label)}: {counts[k]}")
        self.ov_summary.setText("   ·   ".join(parts) + _TF('   ·   період {0}', mr.fmt_period(t0, t1)))

    # ================================ пристрій ================================
    def _build_device(self):
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, SPACE["sm"], 0, 0)
        bar = QHBoxLayout()
        bar.setSpacing(SPACE["sm"])
        bar.addWidget(set_secondary(BodyLabel(_T("Пристрій:"))))
        self.device_combo = ComboBox()
        self.device_combo.setMinimumWidth(200)
        self.device_combo.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.device_combo)
        btn_csv = TransparentPushButton(FIF.DOWNLOAD, "CSV")
        btn_csv.setToolTip(_T("Сирі вимірювання пристрою за період у CSV"))
        btn_csv.clicked.connect(self.export_csv)
        bar.addWidget(btn_csv)
        btn_rep = TransparentPushButton(FIF.DOCUMENT, plain(_T("📄 Звіт по пристрою")))
        btn_rep.clicked.connect(lambda: self.open_report([self.device_combo.currentText()]))
        bar.addWidget(btn_rep)
        btn_clear = TransparentToolButton(FIF.DELETE)
        btn_clear.setToolTip(plain(_T("🗑 Очистити історію")))
        btn_clear.clicked.connect(self.clear_history)
        bar.addWidget(btn_clear)
        bar.addStretch()
        self.info = set_secondary(CaptionLabel(""))
        bar.addWidget(self.info)
        outer.addLayout(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll, 1)
        body = QWidget()
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(10)

        # ---------------- плитки ----------------
        grid = QGridLayout()
        grid.setSpacing(8)
        self.kpi = {}
        for i, (k, t) in enumerate((("verdict", _T("Оцінка")), ("avail", _T("Доступність")), ("temp", _T("Температура")),
                                    ("mem", "RAM"), ("load", _T("Навантаження")), ("ping", _T("Пінг")), ("samples", _T("Дані")))):
            tile = KpiTile(t)
            self.kpi[k] = tile
            grid.addWidget(tile, 0, i)
        lay.addLayout(grid)
        self.reasons = BodyLabel("")
        self.reasons.setWordWrap(True)
        lay.addWidget(self.reasons)

        # ---------------- живлення ----------------
        self.power_card = CardWidget()
        pl = QVBoxLayout(self.power_card)
        pl.setContentsMargins(16, 12, 16, 12)
        pl.setSpacing(6)
        pl.addWidget(set_font_px(StrongBodyLabel(plain(_T("⚡ Живлення та охолодження"))), FONT_PX["body_strong"]))
        self.power_verdict = BodyLabel("")
        self.power_verdict.setWordWrap(True)
        pl.addWidget(self.power_verdict)
        self.power_grid = QGridLayout()
        self.power_grid.setHorizontalSpacing(24)
        self.power_grid.setVerticalSpacing(4)
        pl.addLayout(self.power_grid)
        self.power_stats = set_secondary(CaptionLabel(""))
        self.power_stats.setWordWrap(True)
        pl.addWidget(self.power_stats)

        # ---------------- графіки ----------------
        self.ch_temp = LineChart(_T("Температура CPU"), " °C", "#f97316",
                                 thresholds=[(70, "#facc15", "70°"), (80, "#ef4444", "80°")], agg="max")
        self.ch_mem = LineChart("RAM", " %", "#38bdf8", y_min=0, y_max=100, thresholds=[(90, "#ef4444", "90%")], decimals=0)
        self.ch_load = LineChart(_T("Навантаження CPU (load average 1 хв)"), "", "#a78bfa", y_min=0, agg="max", decimals=2)
        self.ch_ping = LineChart(_T("Пінг"), " ms", "#4ade80", y_min=0, agg="max", decimals=0)
        self.ch_disk = LineChart(_T("Диск /"), " %", "#f472b6", y_min=0, y_max=100, thresholds=[(90, "#ef4444", "90%")],
                                 decimals=0, min_height=140)
        # два стовпці графіків — компактніше і зручніше порівнювати
        cg = QGridLayout()
        cg.setSpacing(10)
        cg.addWidget(self._card(self.ch_temp), 0, 0)
        cg.addWidget(self._card(self.ch_mem), 0, 1)
        cg.addWidget(self._card(self.ch_load), 1, 0)
        cg.addWidget(self._card(self.ch_ping), 1, 1)
        cg.addWidget(self._card(self.ch_disk), 2, 0)
        self.timeline = FlagTimeline(FLAG_LANES)
        cg.addWidget(self._card(self.timeline), 2, 1)
        lay.addLayout(cg)
        lay.addWidget(self.power_card)

        ev_card = CardWidget()
        el = QVBoxLayout(ev_card)
        el.setContentsMargins(16, 10, 16, 10)
        el.addWidget(set_font_px(StrongBodyLabel(plain(_T("🔔 Події пристрою"))), FONT_PX["body_strong"]))
        self.events = QListWidget()
        self.events.setMinimumHeight(150)
        el.addWidget(self.events)
        lay.addWidget(ev_card)
        lay.addStretch()
        return w

    @staticmethod
    def _card(widget):
        c = CardWidget()
        l = QVBoxLayout(c)
        l.setContentsMargins(6, 6, 6, 6)
        l.addWidget(widget)
        return c

    # ================================ дані ================================
    def _profile_names(self):
        try:
            with open(self.sessions_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return list(data.keys()) if isinstance(data, dict) else []
        except Exception:
            return []

    def _all_names(self):
        return sorted(set(self.store.devices()) | set(self._profile_names()), key=str.lower)

    def _period(self):
        span = RANGES[max(0, self.range_combo.currentIndex())][1]
        now = time.time()
        if span > 0:
            return now - span, now
        if span == -1:
            first = self.store.first_ts()
            return (first or now - 86400), now
        return float(self.from_edit.dateTime().toSecsSinceEpoch()), float(self.to_edit.dateTime().toSecsSinceEpoch())

    def _on_range(self, *_):
        custom = RANGES[self.range_combo.currentIndex()][1] == 0
        for w in (self.lbl_from, self.from_edit, self.lbl_to, self.to_edit):
            w.setVisible(custom)
        self.refresh_all()

    def _on_retention(self, i):
        days = RETENTION[i]
        settings.put(metrics_retention_days=days)
        try:
            self.store.set_retention(days)
        except Exception:
            pass
        self._invalidate()

    def reload_devices(self):
        prev = self.device_combo.currentText() if self.device_combo.count() else ""
        names = self._all_names()
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItems(names)
        i = self.device_combo.findText(prev)
        self.device_combo.setCurrentIndex(i if i >= 0 else 0)
        self.device_combo.blockSignals(False)
        self.refresh_all()

    def select_device(self, name):
        i = self.device_combo.findText(name)
        if i >= 0:
            self.device_combo.setCurrentIndex(i)
        self.tabs.setCurrentIndex(1)

    def on_sample(self, device):
        if self.device_combo.findText(device) < 0:
            self.reload_devices()
        elif self.isVisible() and (self.tabs.currentIndex() == 0 or device == self.device_combo.currentText()):
            self._debounce.start()

    def refresh_all(self, *_):
        if not self.isVisible():
            return
        if self.tabs.currentIndex() == 0:
            self.refresh_overview()
        else:
            self.refresh()

    def _on_busy(self, _b=None):
        busy = self._ov_job.busy() or self._dev_job.busy()
        self.busy_lbl.setText(_T("⏳ Обчислення…") if busy else "")

    def _on_error(self, e):
        self.busy_lbl.setText(_TF("⚠ Помилка: {0}", e))

    def _invalidate(self):
        self._stats_cache.clear()
        self._dev_cache.clear()

    def refresh(self, *_):
        dev = self.device_combo.currentText()
        if not dev:
            return
        t0, t1 = self._period()
        q = quantum(t1 - t0)
        # короткий період — новий вимір одразу видно; довгий — оновлюється раз на квант (див. quantum)
        key = (dev, int(t0 // q), int(t1 // q), self.store.count(dev) if t1 - t0 <= 6 * 3600 else 0)
        hit = self._dev_cache.get(dev)
        if hit and hit[0] == key:
            self._apply_device(dev, hit[1])
            return
        store = self.store

        def work(ctx):
            c = store.query_cols(dev, t0, t1)
            ctx.check()
            ts = c["ts"]
            res = {"t0": t0, "t1": t1, "stats": mr.compute_stats(c, t0, t1), "bands": mr.offline_bands(c, t1)}
            ctx.check()
            res["series"] = {k: downsample(list(zip(ts, c[k])), 700, agg) for k, agg in CHARTS}
            thr = list(zip(ts, c["throttled"]))
            res["runs"] = flag_runs(thr, FLAG_LANES)
            vals = [int(v) for v in c["throttled"] if v is not None]
            res["thr"] = (len(vals), sum(1 for v in vals if v & 1), sum(1 for v in vals if v & 0b1110))
            res["latest"] = {k: store.latest(dev, k) for k in ("throttled", "clock", "volts")}
            res["events"] = [e for e in store.events(dev, t0, 300) if e[0] <= t1]
            res["n"] = len(ts)
            res["n_off"] = len(ts) - sum(1 for o in c["online"] if o)
            return res

        def done(res):
            self._dev_cache = {dev: (key, res)}
            if self.device_combo.currentText() == dev:
                self._apply_device(dev, res)
        self._dev_job.run(work, done, on_error=self._on_error)

    def _apply_device(self, dev, res):
        t0, t1, bands = res["t0"], res["t1"], res["bands"]
        for (k, _agg), ch in zip(CHARTS, (self.ch_temp, self.ch_mem, self.ch_load, self.ch_ping, self.ch_disk)):
            ch.set_data(res["series"][k], t0, t1, bands)
        self.timeline.set_data([], t0, t1, runs=res["runs"])
        self._update_kpi(res["stats"])
        self._update_power(res["latest"], res["thr"])
        self._update_events(res["events"])
        self.info.setText(_TF('{0} вимірювань', res["n"]) + (f" • offline: {res['n_off']}" if res["n_off"] else ""))

    def _update_kpi(self, st):
        v = st["verdict"]
        self.kpi["verdict"].set(mr.VERDICT_TEXT[v], "", {"ok": "ok", "warn": "warn", "bad": "bad"}.get(v))
        av = st["availability"]
        self.kpi["avail"].set(mr.fmt_v(av, 2, "%"),
                              _TF('{0} відкл. · простій {1}', st['offline_episodes'], mr.fmt_duration(st['downtime']))
                              if st["offline_episodes"] else _T("без відключень"), mr.level("availability", av))
        g = lambda k, f: (st.get(k) or {}).get(f)
        self.kpi["temp"].set(mr.fmt_v(g("temp", "last"), 1, "°C"),
                             _TF('макс {0} · сер {1}', mr.fmt_v(g('temp', 'max'), 1, '°C'), mr.fmt_v(g('temp', 'avg'), 1, '°C')),
                             mr.level("temp", g("temp", "last")))
        self.kpi["mem"].set(mr.fmt_v(g("mem", "last"), 0, "%"),
                            _TF('макс {0} · сер {1}', mr.fmt_v(g('mem', 'max'), 0, '%'), mr.fmt_v(g('mem', 'avg'), 0, '%')),
                            mr.level("mem", g("mem", "last")))
        self.kpi["load"].set(mr.fmt_v(g("load", "last"), 2),
                             _TF('макс {0} · сер {1}', mr.fmt_v(g('load', 'max'), 2), mr.fmt_v(g('load', 'avg'), 2)))
        self.kpi["ping"].set(mr.fmt_v(g("ping", "last"), 0, _T("мс")),
                             _TF('p95 {0} · сер {1}', mr.fmt_v(g('ping', 'p95'), 0, _T('мс')), mr.fmt_v(g('ping', 'avg'), 0, _T('мс'))),
                             mr.level("ping", g("ping", "p95")))
        self.kpi["samples"].set(str(st["samples"]),
                                _TF('покриття {0}', mr.fmt_v(st['coverage'], 0, '%')) +
                                (_TF(' · крок ~{0}', mr.fmt_duration(st['interval'])) if st.get("interval") else ""))
        col = level_color(v) or kind_color("dim")
        self.reasons.setText("".join(f"<div style='color:{col}'>• {r}</div>" for r in st["reasons"]))

    def _update_power(self, latest_vals, thr_counts):
        while self.power_grid.count():
            it = self.power_grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        latest = latest_vals.get("throttled")
        if latest is None:
            self.power_verdict.setText(plain(_T("ℹ️ Даних про живлення ще немає. Потрібна Raspberry Pi OS із `vcgencmd`; дані "
                                       "з'являються після опитування пристрою (вкладка «Стан груп»).")))
            self.power_verdict.setStyleSheet("")
            self.power_stats.setText("")
            return
        v = int(latest[1])
        age = int(time.time() - latest[0])
        d = power_status.decode(v)
        if d["undervolt"]:
            verdict, col = _T("⚡ Недостатня напруга ЗАРАЗ! Перевірте блок живлення (5 В / 3 А) і якість кабелю."), "err"
        elif d["throttled"]:
            verdict, col = _T("🔥 Процесор знижує частоту (тротлінг/перегрів). Перевірте охолодження."), "warn"
        elif d["hist"]:
            verdict, col = _T("⚠️ Зараз усе гаразд, але з моменту завантаження були проблеми з живленням/охолодженням."), "warn"
        else:
            verdict, col = _T("✅ Живлення й охолодження в нормі."), "ok"
        self.power_verdict.setText(plain(verdict))
        self.power_verdict.setStyleSheet(f"color:{kind_color(col)}; font-weight:700;")
        self.power_grid.addWidget(BodyLabel(_T("<b>Зараз</b>")), 0, 0)
        self.power_grid.addWidget(BodyLabel(_T("<b>З моменту завантаження</b>")), 0, 1)
        row = 1
        for bit, (name, hint) in power_status.NOW.items():
            on = bool(v & (1 << bit))
            lb = BodyLabel(f"{dot('err' if on else 'ok')} {name}")
            lb.setToolTip(hint)
            self.power_grid.addWidget(lb, row, 0)
            row += 1
        row = 1
        for bit, name in power_status.HIST.items():
            on = bool(v & (1 << bit))
            self.power_grid.addWidget(BodyLabel(f"{dot('warn' if on else 'dim')} {name}"), row, 1)
            row += 1
        total, under, thr = thr_counts
        raw = _TF('get_throttled = 0x{0:X} (оновлено {1} с тому)', v, age)
        if total:
            raw += (_TF('  •  за період: недостатня напруга у {0} із {1} вимірювань ({2}%), тротлінг — {3} ({4}%)', under, total, 100 * under // total, thr, 100 * thr // total))
        clk = latest_vals.get("clock")
        volts = latest_vals.get("volts")
        if clk:
            raw += _TF('  •  частота ARM: {0:.0f} МГц', clk[1])
        if volts:
            raw += _TF('  •  напруга ядра: {0:.3f} В', volts[1])
        self.power_stats.setText(raw)

    def _update_events(self, events):
        self.events.setUpdatesEnabled(False)
        self.events.clear()
        for ts, device, kind, text in events:
            it = QListWidgetItem(f"[{time.strftime('%d.%m %H:%M:%S', time.localtime(ts))}]  {text}")
            col = EVENT_KIND.get(kind or "")
            if col:
                it.setForeground(QColor(kind_color(col)))
            self.events.addItem(it)
        if self.events.count() == 0:
            self.events.addItem(_T("Подій за цей період немає."))
        self.events.setUpdatesEnabled(True)

    # ================================ дії ================================
    def open_report(self, devices=None):
        from .metrics_export import MetricsExportDialog
        if devices is None or devices is False:
            devices = self._ov_selected() if self.tabs.currentIndex() == 0 else [self.device_combo.currentText()]
        custom = RANGES[self.range_combo.currentIndex()][1] in (0, -1)
        dlg = MetricsExportDialog(self.store, self.sessions_file, preselect=[d for d in devices if d],
                                  period=self._period() if custom else None, parent=self)
        if not custom:
            dlg.set_span(RANGES[self.range_combo.currentIndex()][1])
        dlg.exec()

    def export_csv(self):
        dev = self.device_combo.currentText()
        if not dev:
            return
        t0, _t1 = self._period()
        path, _ = QFileDialog.getSaveFileName(self, _T("Зберегти CSV"), f"{dev}-metrics.csv", "CSV (*.csv)")
        if path:
            try:
                n = self.store.export_csv(dev, t0, path)
                QMessageBox.information(self, _T("Експорт"), _TF('Збережено {0} рядків.', n))
            except Exception as e:
                QMessageBox.critical(self, _T("Помилка"), str(e))

    def clear_history(self):
        dev = self.device_combo.currentText()
        if dev and QMessageBox.question(
                self, _T("Очистити історію"), _TF('Видалити всю збережену історію «{0}»?', dev),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.store.clear_device(dev)
            self._invalidate()
            self.refresh_all()

    def clear_all(self):
        """Повністю очистити базу метрик (усі пристрої, усі події) — з підтвердженням; VACUUM у фоні."""
        n = self.store.count()
        size = fmt_size(self.store.size_bytes())
        if QMessageBox.question(
                self, _T("Очистити всі метрики"),
                _TF("Видалити ВСЮ історію метрик і подій усіх пристроїв ({0} вимірювань, база {1})?\n"
                    "Цю дію не можна скасувати.", n, size),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.btn_clear_all.setEnabled(False)
        store = self.store

        def done(deleted):
            self.btn_clear_all.setEnabled(True)
            self._invalidate()
            self.reload_devices()
            self._update_banner()
            self._update_size()
            QMessageBox.information(self, _T("Метрики"), _TF("Видалено записів: {0}. Базу стиснуто.", deleted))

        def failed(e):
            self.btn_clear_all.setEnabled(True)
            QMessageBox.critical(self, _T("Помилка"), str(e))
        self._ov_job.run(lambda ctx: store.clear_all(), done, on_error=failed)

    def _update_size(self):
        try:
            self.btn_clear_all.setToolTip(
                _T("Видалити всю історію вимірювань і подій усіх пристроїв і стиснути файл бази") + "\n" +
                _TF("Зараз: {0} вимірювань, {1}", self.store.count(), fmt_size(self.store.size_bytes())))
        except Exception:
            pass

    def showEvent(self, e):
        super().showEvent(e)
        self._update_banner()
        self._update_size()
        self.refresh_all()

    def shutdown(self):
        for j in (self._ov_job, self._dev_job):
            j.shutdown()
