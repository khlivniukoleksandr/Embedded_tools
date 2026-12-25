"""Діалог «Звіт по метриках»: картки пристроїв (стан, спарклайн, покриття даними, власний період), пошук і групи,
швидкий вибір, період одним кліком, формати PDF / Excel / HTML, вміст, живе зведення вибору і розклад автозвітів."""
from core.i18n import _T, _TF
import os
import time

from PyQt6.QtCore import QDateTime, QPointF, QRectF, QThread, QTime, QTimer, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QButtonGroup, QDateTimeEdit, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                             QLabel, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSplitter,
                             QTimeEdit, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, LineEdit, PrimaryPushButton, PushButton,
                            SpinBox, StrongBodyLabel, SubtitleLabel, TransparentPushButton, TransparentToolButton)
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.bg import LatestJob
from core.theme import color, qcolor
from core.ui import Card, icon_pixmap, is_dark, set_secondary
from .dialogs import tone_label
from .menu_icons import icon_button, plain, split_emoji
from . import metrics_report as mr
from . import report_scheduler as sched

PRESETS = [(_T("1 год"), 3600), (_T("6 год"), 6 * 3600), (_T("24 год"), 86400), (_T("3 доби"), 3 * 86400),
           (_T("7 днів"), 7 * 86400), (_T("30 днів"), 30 * 86400), (_T("Уся історія"), -1), (_T("Свій…"), 0)]
FORMATS = [("pdf", "📄", "PDF", _T("дашборд для читання й друку")),
           ("xlsx", "📊", "Excel", _T("таблиці, діаграми, календар")),
           ("html", "🌐", "HTML", _T("інтерактивні графіки, один файл"))]
VERDICT_DOT = {"ok": "#22c55e", "warn": "#f59e0b", "bad": "#ef4444", "nodata": "#94a3b8"}


def _dt_edit(ts):
    e = QDateTimeEdit(QDateTime.fromSecsSinceEpoch(int(ts)))
    e.setCalendarPopup(True)
    e.setDisplayFormat("dd.MM.yyyy HH:mm")
    return e


def _accent():
    return QColor(settings.get("accent") or "#4f46e5")


def _rgba(c, a):
    return f"rgba({c.red()},{c.green()},{c.blue()},{a})"


class _ReportThread(QThread):
    progress = pyqtSignal(int, str)
    done = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, store, items, meta, outputs, opts):
        super().__init__()
        self.store, self.items, self.meta, self.outputs, self.opts = store, items, meta, outputs, opts

    def run(self):
        try:
            data = mr.collect(self.store, self.items, self.meta, progress=self.progress.emit,
                              compare=self.opts.get("compare", True))
            made = []
            for kind, path in self.outputs:
                fn = {"xlsx": mr.export_xlsx, "html": mr.export_html}.get(kind, mr.export_pdf)
                fn(data, path, self.opts, progress=self.progress.emit)
                made.append(path)
            self.done.emit(made)
        except PermissionError as e:
            self.failed.emit(_TF('Не вдалося записати файл (можливо, він відкритий в Excel / переглядачі PDF):\n{0}', e))
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


# ======================================================================= віджети
class Spark(QWidget):
    """Спарклайн: лінія з заливкою + смуга покриття даними знизу."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.vals, self.cover, self.color = [], [], QColor("#f97316")
        self.setFixedHeight(34)
        self.setMinimumWidth(90)

    def set_data(self, vals, cover, color):
        self.vals, self.cover, self.color = vals, cover, QColor(color)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height() - 6
        pts = [(i, v) for i, v in enumerate(self.vals) if v is not None]
        if len(pts) >= 2:
            vs = [v for _, v in pts]
            lo, hi = min(vs), max(vs)
            hi = hi if hi > lo else lo + 1
            n = max(1, len(self.vals) - 1)
            X = lambda i: 1 + i / n * (w - 2)
            Y = lambda v: 2 + (h - 4) * (1 - (v - lo) / (hi - lo))
            path = QPainterPath(QPointF(X(pts[0][0]), Y(pts[0][1])))
            for i, v in pts[1:]:
                path.lineTo(QPointF(X(i), Y(v)))
            area = QPainterPath(path)
            area.lineTo(QPointF(X(pts[-1][0]), h))
            area.lineTo(QPointF(X(pts[0][0]), h))
            area.closeSubpath()
            fill = QColor(self.color)
            fill.setAlpha(45)
            p.fillPath(area, fill)
            p.setPen(QPen(self.color, 1.4))
            p.drawPath(path)
        else:
            p.setPen(qcolor("text_secondary"))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, _T("немає даних за період"))
        if self.cover:
            n = len(self.cover)
            bw = w / n
            for i, c in enumerate(self.cover):
                col = qcolor("border") if c is None else \
                    QColor("#22c55e" if c >= 99.9 else "#f59e0b" if c > 0 else "#ef4444")
                p.fillRect(QRectF(i * bw, h + 2, bw + 0.3, 3), col)
        p.end()


class Ring(QWidget):
    def __init__(self, size=84, parent=None):
        super().__init__(parent)
        self.score, self.color, self.sub = None, QColor("#94a3b8"), ""
        self.setFixedSize(size, size)

    def set(self, score, color, sub=""):
        self.score, self.color, self.sub = score, QColor(color), sub
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.width()
        r = QRectF(7, 7, s - 14, s - 14)
        pen = QPen(qcolor("border"), 9)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(r, 0, 360 * 16)
        if self.score is not None:
            pen.setColor(self.color)
            p.setPen(pen)
            p.drawArc(r, 90 * 16, -int(max(1, self.score) / 100 * 360 * 16))
        f = p.font()
        f.setPointSizeF(s * 0.2)
        f.setBold(True)
        p.setFont(f)
        p.setPen(qcolor("text"))
        p.drawText(QRectF(0, s * 0.22, s, s * 0.4), Qt.AlignmentFlag.AlignCenter, "—" if self.score is None else str(self.score))
        f.setPointSizeF(s * 0.07)
        f.setBold(False)
        p.setFont(f)
        p.setPen(qcolor("text_secondary"))
        p.drawText(QRectF(0, s * 0.58, s, s * 0.2), Qt.AlignmentFlag.AlignCenter, self.sub)
        p.end()


class DeviceCard(QFrame):
    toggled = pyqtSignal()

    def __init__(self, name, meta, span, parent=None):
        super().__init__(parent)
        self.name, self.meta, self.span = name, meta, span
        self.checked = False
        self.filtered = False           # прихована пошуком / групою
        self._per_init = False
        self.verdict = "nodata"
        self.stats = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("devcard")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 9, 12, 9)
        v.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.chk = CheckBox("")
        self.chk.setFixedWidth(26)
        self.chk.toggled.connect(self._from_box)
        top.addWidget(self.chk)
        self.dot = QLabel("●")
        top.addWidget(self.dot)
        self.title = StrongBodyLabel(name)
        top.addWidget(self.title)
        if meta.get("group"):
            chip = QLabel(meta["group"])
            chip.setObjectName("chip")
            top.addWidget(chip)
        top.addStretch(1)
        self.badge = QLabel("")
        self.badge.setObjectName("badge")
        top.addWidget(self.badge)
        v.addLayout(top)
        self.spark = Spark()
        v.addWidget(self.spark)
        self.info = CaptionLabel(self._span_text())
        set_secondary(self.info)
        self.info.setWordWrap(True)
        self.info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        v.addWidget(self.info)
        self.per = QWidget()
        pl = QGridLayout(self.per)
        pl.setContentsMargins(0, 2, 0, 0)
        pl.setHorizontalSpacing(6)
        pl.setVerticalSpacing(3)
        now = time.time()
        self.e0, self.e1 = _dt_edit(now - 86400), _dt_edit(now)
        for r, (lab, e) in enumerate(((_T("з"), self.e0), (_T("по"), self.e1))):
            e.setMinimumWidth(60)
            e.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            pl.addWidget(CaptionLabel(lab), r, 0)
            pl.addWidget(e, r, 1)
        pl.setColumnStretch(1, 1)
        self.per.setVisible(False)
        v.addWidget(self.per)
        v.addStretch(1)
        self.restyle()

    def _span_text(self):
        first, last, cnt = self.span
        host = self.meta.get("host") or ""
        if not cnt:
            return " · ".join(x for x in (host, _T("немає вимірювань")) if x)
        return " · ".join(x for x in (host, _TF("{0} вимір. усього", cnt),
                                       f"{time.strftime('%d.%m', time.localtime(first))} – "
                                       f"{time.strftime('%d.%m %H:%M', time.localtime(last))}") if x)

    def _from_box(self, on):
        if on != self.checked:
            self.checked = on
            self.restyle()
            self.toggled.emit()

    def set_checked(self, on, emit=False):
        self.checked = bool(on)
        self.chk.blockSignals(True)
        self.chk.setChecked(self.checked)
        self.chk.blockSignals(False)
        self.restyle()
        if emit:
            self.toggled.emit()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and not self.per.geometry().contains(e.position().toPoint()):
            self.set_checked(not self.checked, emit=True)
        super().mousePressEvent(e)

    def set_per_device(self, on, t0=None, t1=None, force=False):
        if t0 is not None and on and (force or not self._per_init):
            self.e0.setDateTime(QDateTime.fromSecsSinceEpoch(int(t0)))
            self.e1.setDateTime(QDateTime.fromSecsSinceEpoch(int(t1)))
            self._per_init = True
        self.per.setVisible(on and self.checked)

    def period(self):
        return float(self.e0.dateTime().toSecsSinceEpoch()), float(self.e1.dateTime().toSecsSinceEpoch())

    def set_stats(self, res):
        self.stats = res
        if not res:
            self.verdict = "nodata"
            self.spark.set_data([], [], color("text_secondary"))
            self.badge.setText(_T("немає даних"))
            self.info.setText(self._span_text())
        else:
            st = res["stats"]
            self.verdict = st["verdict"]
            self.spark.set_data(res["spark"], res["cover"], res["color"])
            self.badge.setText(f"{res['score']}" if res.get("score") is not None else "")
            self.badge.setToolTip(_T("Попередня оцінка 0–100 за період"))
            bits = [_TF("{0} вимір.", st["samples"]), _TF("доступн. {0}", mr.fmt_v(st["availability"], 1, "%"))]
            if st.get("temp"):
                bits.append(_TF("t° макс {0}", mr.fmt_v(st["temp"]["max"], 0, "°C")))
            if st.get("offline_episodes"):
                bits.append(_TF("відключ.: {0}", st["offline_episodes"]))
            self.info.setText(" · ".join(bits))
            self.info.setToolTip(self._span_text() + "\n" + "\n".join(st.get("reasons") or []))
        self.restyle()

    def restyle(self):
        dark = is_dark()
        acc = _accent()
        bg = color("surface")
        border = color("border")
        if self.checked:
            bg = _rgba(acc, 0.16 if dark else 0.07)
            border = acc.name()
        vcol = VERDICT_DOT.get(self.verdict, "#94a3b8")
        from .report_analysis import grade
        bcol = grade(self.stats.get("score"))[1] if self.stats else "#94a3b8"
        self.dot.setStyleSheet(f"color:{vcol}; font-size:15px;")
        self.dot.setToolTip(mr.VERDICT_TEXT.get(self.verdict, ""))
        self.setStyleSheet(
            f"#devcard {{ background:{bg}; border:{2 if self.checked else 1}px solid {border}; border-radius:12px; }}"
            f"#devcard:hover {{ border-color:{acc.name()}; }}"
            f"#chip {{ color:{color('text_secondary')}; background:{color('surface_alt')};"
            f" border-radius:9px; padding:1px 8px; font-size:11px; }}"
            f"#badge {{ color:white; background:{bcol}; border-radius:9px; padding:1px 8px; font-weight:bold; font-size:11px; }}")
        self.badge.setVisible(bool(self.badge.text()))


class Tile(QFrame):
    """Перемикач-плитка (формат файлу)."""
    changed = pyqtSignal()

    def __init__(self, icon, title, desc, parent=None):
        super().__init__(parent)
        self.on = False
        self.setObjectName("tile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(1)
        r = QHBoxLayout()
        # емодзі формату → Fluent-іконка в кольорі теми
        ic = QLabel()
        fluent, _rest = split_emoji(icon + " x")
        ic.setPixmap(icon_pixmap(fluent or FIF.DOCUMENT, 20))
        r.addWidget(ic)
        r.addWidget(StrongBodyLabel(title))
        r.addStretch(1)
        self.mark = QLabel("")
        r.addWidget(self.mark)
        v.addLayout(r)
        d = CaptionLabel(desc)
        d.setWordWrap(True)
        set_secondary(d)
        v.addWidget(d)
        self.restyle()

    def set_on(self, on):
        self.on = bool(on)
        self.restyle()

    def mousePressEvent(self, e):
        self.set_on(not self.on)
        self.changed.emit()
        super().mousePressEvent(e)

    def restyle(self):
        dark = is_dark()
        acc = _accent()
        bg = _rgba(acc, 0.16 if dark else 0.08) if self.on else color("surface")
        border = acc.name() if self.on else color("border")
        self.setStyleSheet(f"#tile {{ background:{bg}; border:{2 if self.on else 1}px solid {border}; border-radius:12px; }}")
        self.mark.setText("✓" if self.on else "")
        self.mark.setStyleSheet(f"color:{acc.name()}; font-weight:bold; font-size:15px; background:transparent;")


def _seg_qss():
    acc = _accent()
    return (f"QPushButton {{ border:1px solid {color('border_strong')}; border-radius:14px; padding:5px 12px;"
            f" background:{color('surface')}; color:{color('text')}; }}"
            f"QPushButton:hover {{ border-color:{acc.name()}; }}"
            f"QPushButton:checked {{ background:{acc.name()}; border-color:{acc.name()}; color:{color('on_accent')}; font-weight:bold; }}")


def _seg_button(text):
    b = QPushButton(text)
    b.setCheckable(True)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet(_seg_qss())
    return b


# ======================================================================= діалог
class MetricsExportDialog(QDialog):
    def __init__(self, store, sessions_file, preselect=None, period=None, parent=None):
        super().__init__(parent)
        self.store = store
        self.meta = mr.read_profiles_meta(sessions_file)
        self.thread = None
        self._job = LatestJob(self, "report-preview")
        self._stats_timer = QTimer(self, singleShot=True, interval=250)
        self._stats_timer.timeout.connect(self._load_stats)
        self.setWindowTitle(_T("Звіт по метриках"))
        self.resize(1240, 800)
        root = QVBoxLayout(self)
        root.setSpacing(10)
        head = QHBoxLayout()
        tl = QVBoxLayout()
        tl.setSpacing(0)
        tl.addWidget(SubtitleLabel(plain(_T("📊 Звіт по метриках пристроїв"))))
        sub = CaptionLabel(_T("Оберіть пристрої, період і формат — буде дашборд з оцінкою стану, динамікою, інцидентами, "
                              "прогнозом, тепловою картою й графіками."))
        set_secondary(sub)
        tl.addWidget(sub)
        head.addLayout(tl, 1)
        root.addLayout(head)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_devices())
        split.addWidget(self._build_settings())
        split.setSizes([640, 560])
        split.setChildrenCollapsible(False)
        root.addWidget(split, 1)
        root.addWidget(self._build_bottom())

        self._fill_devices(preselect or [])
        if period:
            self._set_preset(len(PRESETS) - 1)
            self.from_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(period[0])))
            self.to_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(period[1])))
        else:
            self._set_preset(2)
        self._update_summary()

    # ------------------------------------------------------------------ побудова
    def _build_devices(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 8, 0)
        v.setSpacing(8)
        r = QHBoxLayout()
        self.search = LineEdit()
        self.search.setPlaceholderText(_T("🔎 Пошук за назвою, хостом, тегом…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        r.addWidget(self.search, 1)
        v.addLayout(r)
        # групи-чипи
        self.group_bar = QHBoxLayout()
        self.group_bar.setSpacing(6)
        self.group_btns = QButtonGroup(self)
        self.group_btns.setExclusive(True)
        groups = sorted({m.get("group") or "" for m in self.meta.values()} - {""}, key=str.lower)
        for i, g in enumerate([""] + groups):
            b = _seg_button(_T("Усі групи") if not g else g)
            b.setProperty("group", g)
            b.setChecked(i == 0)
            b.setMinimumWidth(b.sizeHint().width() + 12)
            self.group_btns.addButton(b)
            self.group_bar.addWidget(b)
        self.group_btns.buttonClicked.connect(self._filter)
        self.group_bar.addStretch(1)
        gw = QWidget()
        gw.setLayout(self.group_bar)
        gs = QScrollArea()
        gs.setWidget(gw)
        gs.setWidgetResizable(True)
        gs.setFrameShape(QFrame.Shape.NoFrame)
        self.group_bar.setContentsMargins(0, 4, 0, 4)
        gs.setFixedHeight(50)
        gs.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        gs.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        v.addWidget(gs)
        # швидкий вибір
        r = QHBoxLayout()
        r.setSpacing(6)
        for text, tip, fn in ((_T("✓ Усі видимі"), "", lambda: self._quick("all")),
                              (_T("✕ Жодного"), "", lambda: self._quick("none")),
                              (_T("📈 З даними"), _T("Пристрої, для яких є вимірювання за обраний період"), lambda: self._quick("data")),
                              (_T("⚠ Проблемні"), _T("Пристрої зі станом «Увага» або «Проблема» за період"), lambda: self._quick("bad"))):
            b = icon_button(text, TransparentPushButton, tip)
            b.clicked.connect(fn)
            r.addWidget(b)
        r.addStretch(1)
        self.sel_lbl = BodyLabel("")
        r.addWidget(self.sel_lbl)
        v.addLayout(r)
        self.cards_area = QScrollArea()
        self.cards_area.setWidgetResizable(True)
        self.cards_area.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_host = QWidget()
        self.cards_host.setObjectName("cardshost")
        self.cards_host.setStyleSheet("#cardshost { background: transparent; }")
        self.cards_area.setStyleSheet("QScrollArea { background: transparent; }")
        self.cards_lay = QGridLayout(self.cards_host)
        self.cards_lay.setContentsMargins(0, 0, 6, 0)
        self.cards_lay.setSpacing(8)
        self.cards_area.setWidget(self.cards_host)
        v.addWidget(self.cards_area, 1)
        self.empty_lbl = BodyLabel(_T("Нічого не знайдено"))
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_secondary(self.empty_lbl)
        self.empty_lbl.hide()
        v.addWidget(self.empty_lbl)
        return w

    def _build_settings(self):
        outer = QScrollArea()
        outer.setWidgetResizable(True)
        outer.setFrameShape(QFrame.Shape.NoFrame)
        w = QWidget()
        outer.setWidget(w)
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 0, 6, 0)
        v.setSpacing(10)

        # ---------------- зведення вибору ----------------
        c = Card()
        r = QHBoxLayout()
        self.ring = Ring(100)
        r.addWidget(self.ring)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.sum_title = StrongBodyLabel("")
        col.addWidget(self.sum_title)
        self.sum_text = CaptionLabel("")
        self.sum_text.setWordWrap(True)
        col.addWidget(self.sum_text)
        self.sum_chips = QLabel("")
        self.sum_chips.setTextFormat(Qt.TextFormat.RichText)
        col.addWidget(self.sum_chips)
        r.addLayout(col, 1)
        c.body.addLayout(r)
        v.addWidget(c)

        # ---------------- період ----------------
        c = Card(plain(_T("🗓 Період")))
        grid = QGridLayout()
        grid.setSpacing(6)
        self.preset_btns = QButtonGroup(self)
        for i, (t, _s) in enumerate(PRESETS):
            b = _seg_button(t)
            self.preset_btns.addButton(b, i)
            grid.addWidget(b, i // 4, i % 4)
        self.preset_btns.idClicked.connect(self._on_preset)
        c.body.addLayout(grid)
        r = QHBoxLayout()
        now = time.time()
        self.from_edit, self.to_edit = _dt_edit(now - 86400), _dt_edit(now)
        r.addWidget(CaptionLabel(_T("з")))
        r.addWidget(self.from_edit, 1)
        r.addWidget(CaptionLabel(_T("по")))
        r.addWidget(self.to_edit, 1)
        c.body.addLayout(r)
        for e in (self.from_edit, self.to_edit):
            e.dateTimeChanged.connect(self._on_manual_dt)
        self.chk_each = CheckBox(_T("Окремий період для кожного пристрою (поля з'являться в картках)"))
        self.chk_each.toggled.connect(self._on_each)
        c.body.addWidget(self.chk_each)
        self.chk_compare = CheckBox(_T("Порівняти з попереднім таким самим періодом (▲▼ у звіті)"))
        self.chk_compare.setChecked(settings.get("report_compare") is not False)
        c.body.addWidget(self.chk_compare)
        v.addWidget(c)

        # ---------------- формат ----------------
        c = Card(plain(_T("📦 Формат")))
        r = QHBoxLayout()
        r.setSpacing(8)
        fmts = settings.get("report_formats") or ["pdf", "xlsx"]
        self.tiles = {}
        for k, icon, title, desc in FORMATS:
            t = Tile(icon, title, desc)
            t.set_on(k in fmts)
            t.changed.connect(self._update_summary)
            self.tiles[k] = t
            r.addWidget(t, 1)
        c.body.addLayout(r)
        v.addWidget(c)

        # ---------------- вміст ----------------
        c = Card(plain(_T("🧩 Вміст")))
        g = QGridLayout()
        self.chk_charts = CheckBox(_T("Графіки й теплові карти"))
        self.chk_charts.setChecked(True)
        self.chk_events = CheckBox(_T("Журнал подій"))
        self.chk_events.setChecked(True)
        self.chk_raw = CheckBox(_T("Сирі вимірювання (Excel)"))
        self.chk_raw.setToolTip(_T("Окремий аркуш з усіма вимірюваннями — може бути великим"))
        self.max_ev = SpinBox()
        self.max_ev.setRange(10, 1000)
        self.max_ev.setValue(60)
        g.addWidget(self.chk_charts, 0, 0)
        g.addWidget(self.chk_events, 0, 1)
        g.addWidget(self.chk_raw, 1, 0)
        rr = QHBoxLayout()
        rr.addWidget(CaptionLabel(_T("подій у PDF:")))
        rr.addWidget(self.max_ev)
        rr.addStretch(1)
        g.addLayout(rr, 1, 1)
        c.body.addLayout(g)
        for ch in (self.chk_charts, self.chk_events, self.chk_raw):
            ch.toggled.connect(self._update_summary)
        v.addWidget(c)

        # ---------------- куди ----------------
        c = Card(plain(_T("💾 Куди зберегти")))
        r = QHBoxLayout()
        self.dir_edit = LineEdit()
        docs = os.path.expanduser("~/Documents")
        self.dir_edit.setText(settings.get("report_dir") or (docs if os.path.isdir(docs) else os.path.expanduser("~")))
        r.addWidget(self.dir_edit, 1)
        b = TransparentToolButton(FIF.FOLDER)
        b.setToolTip(_T("Вибрати папку…"))
        b.clicked.connect(self._pick_dir)
        r.addWidget(b)
        c.body.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(CaptionLabel(_T("Назва файлу:")))
        self.name_edit = LineEdit()
        self.name_edit.setText(time.strftime("metrics_report_%Y%m%d_%H%M"))
        r.addWidget(self.name_edit, 1)
        c.body.addLayout(r)
        self.chk_open = CheckBox(_T("Відкрити після створення"))
        self.chk_open.setChecked(settings.get("report_open") is not False)
        c.body.addWidget(self.chk_open)
        v.addWidget(c)

        v.addWidget(self._build_schedule())
        v.addStretch(1)
        return outer

    def _build_schedule(self):
        cfg = sched.config()
        c = Card(plain(_T("⏰ Розклад автозвітів")), _T("Програма сама сформує звіт у вказану папку (поки вона запущена). "
                                                 "Пристрої, формати й вміст — як обрано в цьому вікні; без вибору — "
                                                 "усі пристрої з даними."))
        self.sch_on = CheckBox(_T("Формувати звіт автоматично"))
        self.sch_on.setChecked(cfg["enabled"])
        c.body.addWidget(self.sch_on)
        r = QHBoxLayout()
        self.sch_freq = ComboBox()
        for k, t in sched.FREQS:
            self.sch_freq.addItem(t, userData=k)
        self.sch_freq.setCurrentIndex([k for k, _ in sched.FREQS].index(cfg["freq"]) if cfg["freq"] in dict(sched.FREQS) else 1)
        r.addWidget(self.sch_freq)
        self.sch_wd = ComboBox()
        self.sch_wd.addItems(sched.WEEKDAYS)
        self.sch_wd.setCurrentIndex(int(cfg["weekday"]) % 7)
        r.addWidget(self.sch_wd)
        self.sch_day = SpinBox()
        self.sch_day.setRange(1, 28)
        self.sch_day.setValue(int(cfg["day"]))
        self.sch_day.setToolTip(_T("День місяця"))
        r.addWidget(self.sch_day)
        r.addWidget(CaptionLabel(_T("о")))
        self.sch_time = QTimeEdit(QTime.fromString(cfg["time"], "HH:mm"))
        self.sch_time.setDisplayFormat("HH:mm")
        r.addWidget(self.sch_time)
        r.addStretch(1)
        c.body.addLayout(r)
        r = QHBoxLayout()
        self.sch_period = ComboBox()
        for s, t in sched.PERIODS:
            self.sch_period.addItem(t, userData=s)
        per = [s for s, _ in sched.PERIODS]
        self.sch_period.setCurrentIndex(per.index(cfg["period"]) if cfg["period"] in per else 1)
        r.addWidget(self.sch_period)
        r.addStretch(1)
        b = icon_button(_T("💾 Зберегти розклад"))
        b.clicked.connect(self._save_schedule)
        r.addWidget(b)
        c.body.addLayout(r)
        self.sch_info = CaptionLabel("")
        self.sch_info.setWordWrap(True)
        c.body.addWidget(self.sch_info)
        self.sch_freq.currentIndexChanged.connect(self._sch_ui)
        for wdg in (self.sch_on, ):
            wdg.toggled.connect(self._sch_ui)
        self._sch_ui()
        return c

    def _build_bottom(self):
        w = QWidget()
        r = QHBoxLayout(w)
        r.setContentsMargins(0, 0, 0, 0)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.status = CaptionLabel("")
        set_secondary(self.status)
        col.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.hide()
        col.addWidget(self.progress)
        r.addLayout(col, 1)
        self.btn_folder = icon_button(_T("📂 Відкрити папку"))
        self.btn_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.dir_edit.text())))
        self.btn_folder.hide()
        r.addWidget(self.btn_folder)
        b_close = PushButton(_T("Закрити"))
        b_close.clicked.connect(self.reject)
        r.addWidget(b_close)
        self.btn_go = icon_button(_T("📄 Сформувати звіт"), PrimaryPushButton)
        self.btn_go.setMinimumWidth(200)
        self.btn_go.clicked.connect(self.generate)
        r.addWidget(self.btn_go)
        return w

    # ------------------------------------------------------------------ пристрої
    def _fill_devices(self, preselect):
        names = sorted(set(self.store.devices()) | set(self.meta), key=str.lower)
        self.cards = []
        for n in names:
            card = DeviceCard(n, self.meta.get(n, {}), self.store.span(n))
            card.set_checked(n in preselect)
            card.toggled.connect(self._on_dev_changed)
            self.cards.append(card)
        self._layout_cards()
        self._on_dev_changed()

    def _layout_cards(self):
        while self.cards_lay.count():
            self.cards_lay.takeAt(0)
        cols = 2 if self.cards_area.width() > 560 else 1
        for c in self.cards:
            c.setVisible(not c.filtered)
        vis = [c for c in self.cards if not c.filtered]
        for i, c in enumerate(vis):
            self.cards_lay.addWidget(c, i // cols, i % cols)
        self.cards_lay.setRowStretch(len(vis) // cols + 1, 1)
        self.empty_lbl.setVisible(not vis)
        self._cols = cols

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "cards") and (2 if self.cards_area.width() > 560 else 1) != getattr(self, "_cols", 0):
            self._layout_cards()

    def _filter(self, *_):
        q = self.search.text().strip().lower()
        b = self.group_btns.checkedButton()
        g = b.property("group") if b else ""
        for c in self.cards:
            hay = " ".join([c.name, c.meta.get("host", ""), c.meta.get("group", ""), " ".join(c.meta.get("tags") or [])]).lower()
            c.filtered = not ((not q or q in hay) and (not g or c.meta.get("group") == g))
        self._layout_cards()

    def _quick(self, mode):
        t0, t1 = self._common_period()
        for c in self.cards:
            if c.filtered and mode != "none":
                continue
            if mode == "all":
                on = True
            elif mode == "none":
                on = False
            elif mode == "data":
                first, last, cnt = c.span
                on = bool(cnt) and last >= t0 and first <= t1
            else:
                on = c.verdict in ("warn", "bad")
            c.set_checked(on)
        self._on_dev_changed()

    def selected(self):
        return [c.name for c in self.cards if c.checked]

    def _on_dev_changed(self, *_):
        sel = self.selected()
        self.sel_lbl.setText(_TF("Обрано: {0} з {1}", len(sel), len(self.cards)))
        t0, t1 = self._common_period() if hasattr(self, "preset_btns") else (None, None)
        for c in self.cards:
            c.set_per_device(self.chk_each.isChecked() if hasattr(self, "chk_each") else False, t0, t1)
        self._update_summary()

    # ------------------------------------------------------------------ статистика для карток
    def _load_stats(self):
        t0, t1 = self._common_period()
        store, meta = self.store, self.meta
        names = [c.name for c in self.cards]

        def work(ctx):
            from . import report_analysis as ra
            out = {}
            for n in names:
                ctx.check()
                first, last, cnt = store.span(n)
                if not cnt or last < t0 or first > t1:
                    out[n] = None
                    continue
                cols = store.query_cols(n, t0, t1, cols=("ping", "temp", "mem", "disk", "load", "throttled", "failed"))
                if not cols["ts"]:
                    out[n] = None
                    continue
                m = meta.get(n, {})
                st = mr.compute_stats(cols, t0, t1, mr.thresholds(m), m.get("custom_metrics"))
                key = "temp" if st.get("temp") else "ping"
                sec = max(60.0, (t1 - t0) / 60)
                nb = int((t1 - t0) // sec) + 1
                spark = [None] * nb
                on = [[0, 0] for _ in range(nb)]
                for t, o, v in zip(cols["ts"], cols["online"], cols[key]):
                    i = min(nb - 1, int((t - t0) // sec))
                    on[i][0] += 1
                    on[i][1] += 1 if o else 0
                    if v is not None:
                        spark[i] = v if spark[i] is None else max(spark[i], v)
                cover = [None if a == 0 else 100.0 * b / a for a, b in on]
                out[n] = {"stats": st, "spark": spark, "cover": cover, "color": mr.METRIC_BY_KEY[key][3],
                          "score": ra.health_score(st)}
            return out

        self.status.setText(_T("Рахую статистику за період…"))
        self._job.run(work, self._stats_done, on_error=lambda e: self.status.setText(str(e)))

    def _stats_done(self, res):
        if res is None:
            return
        for c in self.cards:
            c.set_stats(res.get(c.name))
        self.status.setText("")
        self._update_summary()

    # ------------------------------------------------------------------ період
    def _set_preset(self, idx):
        b = self.preset_btns.button(idx)
        if b:
            b.setChecked(True)
        self._on_preset(idx)

    def set_span(self, seconds):
        """Вибрати пресет за тривалістю (з вкладки «Метрики»)."""
        for i, (_t, s) in enumerate(PRESETS):
            if s == seconds:
                self._set_preset(i)
                return

    def _preset_span(self):
        return PRESETS[max(0, self.preset_btns.checkedId())][1]

    def _common_period(self):
        span = self._preset_span()
        now = time.time()
        if span > 0:
            return now - span, now
        if span == -1:
            firsts = [c.span[0] for c in getattr(self, "cards", []) if c.span[2]]
            return (min(firsts) if firsts else now - 86400), now
        return float(self.from_edit.dateTime().toSecsSinceEpoch()), float(self.to_edit.dateTime().toSecsSinceEpoch())

    def _on_preset(self, *_):
        if self._preset_span() != 0:
            t0, t1 = self._common_period()
            for e, v in ((self.from_edit, t0), (self.to_edit, t1)):
                e.blockSignals(True)
                e.setDateTime(QDateTime.fromSecsSinceEpoch(int(v)))
                e.blockSignals(False)
        self._period_changed()

    def _on_manual_dt(self, *_):
        if self._preset_span() != 0:
            self.preset_btns.button(len(PRESETS) - 1).setChecked(True)
        self._period_changed()

    def _period_changed(self):
        if getattr(self, "cards", None) and self.chk_each.isChecked():
            t0, t1 = self._common_period()           # спільний період задає старт для всіх карток
            for c in self.cards:
                c.set_per_device(True, t0, t1, force=True)
        self._stats_timer.start()
        self._update_summary()

    def _on_each(self, on):
        t0, t1 = self._common_period()
        for c in self.cards:
            c.set_per_device(on, t0, t1, force=on)
        self._update_summary()

    def items(self):
        out = []
        common = self._common_period()
        for c in self.cards:
            if c.checked:
                a, b = c.period() if self.chk_each.isChecked() else common
                out.append(mr.ReportItem(c.name, a, b))
        return out

    # ------------------------------------------------------------------ зведення
    def formats(self):
        return [k for k, *_ in FORMATS if self.tiles[k].on]

    def _update_summary(self, *_):
        if not hasattr(self, "tiles") or not hasattr(self, "cards"):
            return
        sel = [c for c in self.cards if c.checked]
        t0, t1 = self._common_period()
        per = _T("окремі періоди") if self.chk_each.isChecked() else mr.fmt_period(t0, t1)
        self.sum_title.setText(_TF("Пристроїв у звіті: {0}", len(sel)) if sel else _T("Оберіть пристрої зліва"))
        fm = self.formats()
        bits = [per, " + ".join(k.upper() if k != "xlsx" else "Excel" for k in fm) or _T("формат не обрано")]
        if "pdf" in fm and sel:
            bits.append(_TF("≈ {0} стор. PDF", 1 + len(sel) * (2 if self.chk_charts.isChecked() else 1)))
        self.sum_text.setText(" · ".join(bits))
        scores = [c.stats["score"] for c in sel if c.stats and c.stats.get("score") is not None]
        if scores:
            from . import report_analysis as ra
            s = int(round(sum(scores) / len(scores)))
            name, col = ra.grade(s)
            self.ring.set(s, col, name)
        else:
            self.ring.set(None, color("text_secondary"), _T("оцінка"))
        counts = {}
        for c in sel:
            counts[c.verdict] = counts.get(c.verdict, 0) + 1
        self.sum_chips.setText("&nbsp;".join(
            f"<span style='color:{VERDICT_DOT[k]}'>●</span> {mr.VERDICT_TEXT[k]}: <b>{counts[k]}</b>&nbsp;&nbsp;"
            for k in ("bad", "warn", "ok", "nodata") if counts.get(k)))
        self.btn_go.setEnabled(bool(sel) and bool(fm) and not (self.thread and self.thread.isRunning()))

    # ------------------------------------------------------------------ розклад
    def _sch_ui(self, *_):
        freq = self.sch_freq.currentData()
        self.sch_wd.setVisible(freq == "weekly")
        self.sch_day.setVisible(freq == "monthly")
        cfg = sched.config()
        if cfg["enabled"]:
            nr = sched.next_run(cfg)
            self.sch_info.setText(_TF("✅ Увімкнено: {0}. Наступний запуск: {1}.", sched.describe(cfg),
                                      mr.fmt_dt(nr) if nr else "—")
                                  + (_TF(" Останній: {0}.", mr.fmt_dt(cfg["last_run"])) if cfg.get("last_run") else ""))
        else:
            self.sch_info.setText(_T("Розклад вимкнено."))

    def _opts(self):
        return {"charts": self.chk_charts.isChecked(), "events": self.chk_events.isChecked(),
                "raw": self.chk_raw.isChecked(), "max_events": self.max_ev.value(), "compare": self.chk_compare.isChecked()}

    def _save_schedule(self):
        cfg = sched.config()
        cfg.update({"enabled": self.sch_on.isChecked(), "freq": self.sch_freq.currentData(),
                    "weekday": self.sch_wd.currentIndex(), "day": self.sch_day.value(),
                    "time": self.sch_time.time().toString("HH:mm"), "period": self.sch_period.currentData(),
                    "devices": self.selected(), "formats": self.formats() or ["pdf"],
                    "folder": self.dir_edit.text().strip() or os.path.expanduser("~"), "opts": self._opts()})
        if cfg["enabled"] and not cfg.get("last_run"):
            cfg["last_run"] = time.time()       # не запускати одразу «пропущений» слот
        sched.save(cfg)
        self._sch_ui()

    # ------------------------------------------------------------------ генерація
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
        fm = self.formats()
        if not fm:
            QMessageBox.information(self, _T("Звіт"), _T("Оберіть формат: PDF, Excel або HTML."))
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
        outputs = [(k, os.path.join(folder, f"{base}.{k}")) for k in fm]
        opts = self._opts()
        settings.put(report_dir=folder, report_formats=fm, report_compare=opts["compare"],
                     report_open=self.chk_open.isChecked())
        self.btn_go.setEnabled(False)
        self.btn_folder.hide()
        self.progress.show()
        set_secondary(self.status)
        self.progress.setValue(0)
        self.thread = _ReportThread(self.store, items, self.meta, outputs, opts)
        self.thread.progress.connect(lambda v, t: (self.progress.setValue(v), self.status.setText(f"{v}%  {t}")))
        self.thread.done.connect(self._done)
        self.thread.failed.connect(self._failed)
        self.thread.start()

    def _done(self, paths):
        self.progress.setValue(100)
        self.status.setText(_T("Готово: ") + ", ".join(os.path.basename(p) for p in paths))
        tone_label(self.status, "ok")
        self.btn_folder.show()
        self._update_summary()
        if self.chk_open.isChecked():
            for p in paths:
                QDesktopServices.openUrl(QUrl.fromLocalFile(p))
        self.name_edit.setText(time.strftime("metrics_report_%Y%m%d_%H%M%S"))

    def _failed(self, msg):
        self.status.setText(_T("Помилка"))
        tone_label(self.status, "err")
        self._update_summary()
        QMessageBox.critical(self, _T("Звіт"), msg)

    def done(self, r):
        if self.thread and self.thread.isRunning():
            self.thread.wait(30000)
        self._job.shutdown()
        super().done(r)
